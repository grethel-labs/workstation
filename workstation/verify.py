"""The restore test (design 5.6): the newest complete point is restored to a throwaway disk in the sealed reader VM
and checked there. A point counts as tested only after that. The workstation itself is not touched."""
from __future__ import annotations

import contextlib
import json
import math
from pathlib import Path

from .backup import POOL_ABORT, POOL_START, _keep, _load, _now, _open, points, pool_use
from .config import Config, Workstation
from .proxmox import PveError
from .restore import GIB, SERIAL, SLOT, RestoreError, _drop, _restic, choose
from .ssh import RemoteError

KINDS = ('sample', 'sqlite', 'git', 'minecraft')


def record(state: Path, name: str) -> dict:
    return _load(state / f'test-{name}.json')


def mark(found: list[dict], state: Path, name: str) -> list[dict]:
    """Say which of these points passed a restore test."""
    tested = record(state, name).get('tested', {})
    return [{**p, 'tested': tested[p['id']]['time'],
             **({'tested_sample_only': True} if tested[p['id']]['sample_only'] else {})}
            if p['id'] in tested else p for p in found]


def _room(cfg: Config, pve, size_gib: int) -> bool:
    data, metadata = pool_use(pve, cfg.defaults.storage)
    total = next(float(p['lv_size']) for p in pve.thin_pools() if 100 * float(p['used']) / float(p['lv_size']) == data)
    return data + 100 * size_gib * GIB / total <= POOL_ABORT and metadata <= POOL_START


def run(cfg: Config, pve, ws: Workstation, state: Path, *, spec: str = 'latest', open_session=None) -> dict:
    password = ws.repository.password.resolve()
    reader = cfg.backup_reader.vmid
    path, before = state / f'test-{ws.name}.json', record(state, ws.name)
    tested = before.get('tested', {})

    def leftovers() -> None:
        if pve.vm(reader) is not None:
            _drop(pve, reader)

    with (open_session or _open)(cfg, pve, ws, state, leftovers=leftovers) as session:
        try:
            found = points(ws, session)
            point = choose(found, spec)
            done = _check(cfg, pve, ws, session, password, point, reader)
        except Exception as exc:
            _keep(path, {'result': 'failed', 'time': _now(), 'error': str(exc)[:500], 'tested': tested,
                         'passed': before.get('passed')})
            raise
        here = {p['id'] for p in found}
    tested = {k: v for k, v in tested.items() if k in here and k != point['id']}
    has_files, good = done.pop('has_files'), done.pop('ok')
    out = {'result': 'ok' if good else 'failed', 'time': _now(), 'point': point['id'],
           'point_time': point['time'], **done}
    if not good:
        bad = [f'{k}: {name}' for k in KINDS for name in out[k]['bad']]
        out['error'] = f'{len(bad)} did not check out: {", ".join(bad[:5])}'
    elif not has_files:
        out['result'] = 'empty'  # nothing to prove: not a failure, and not a tested point either
    elif not out['sample']['checked']:
        out.update(result='failed', error='no file of the sample was checked, so the point is not proven')
    else:
        tested[point['id']] = {'time': out['time'], 'sample_only': out['sample_only']}
    _keep(path, {**out, 'tested': tested, **({'passed': out['time']} if out['result'] == 'ok'
                                             else {'passed': before.get('passed')})})
    return out


def _check(cfg, pve, ws, session, password, point, reader: int) -> dict:
    short = point['id']
    document = json.loads(_restic(ws, session, password, ['dump', short, '/ws-meta/point.json'])['stdout'])
    sample = {rel: h for rel, h in document.get('sample', {}).items() if '\n' not in rel}

    def size(wanted: list[str]) -> int:
        total = _restic(ws, session, password, ['ls', '--json', '--recursive', short, *wanted], sum=True, timeout=3600)
        return math.ceil(total['bytes'] * 1.1 / GIB) + 1

    wanted, sample_only = [f'/ws/{d}' for d in document['disks']], False
    size_gib = size(wanted)
    if not _room(cfg, pve, size_gib):
        wanted, sample_only = [f'/ws/{rel}' for rel in sorted(sample)], True
        size_gib = size(wanted) if wanted else 0
        if not wanted or not _room(cfg, pve, size_gib):
            raise RestoreError(f'{ws.name}: the thin pool has no room for a restore test, not even of a sample')
    try:
        pve.set_config(reader, **{SLOT: f'{cfg.defaults.storage}:{size_gib},serial={SERIAL}'})
        session.transfer(wanted)
        _restic(ws, session, password, ['restore', short, '--target', '/transfer', '--sparse', '--include-file',
                                        '/ws-meta/include.txt'], timeout=24 * 3600)
        done = session.verify({'sample': sample})  # reads files of the workstation; no password after this
        session.unmount()
    finally:
        with contextlib.suppress(PveError, RemoteError):
            _drop(pve, reader)
    return {**done, 'sample_only': sample_only, 'has_files': document.get('files') != 0}

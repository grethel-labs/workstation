"""Restore from a backup point (design 5.5).

The reader restores the wanted paths onto a new transfer disk; that disk is given to the running workstation, which
copies them beside their places and swaps by renaming (guest/restore.py). The workstation never sees the password or
the repository. The reader's lock is held from the first step to the last."""
from __future__ import annotations

import contextlib
import json
import math
import re
import time
from pathlib import Path

from . import reader
from .config import USER_RE, Config, ConfigError, Workstation
from .proxmox import PveError
from .ssh import RemoteError

DISKS = ('home', 'workspace', 'library')
SERVICE_ACCOUNT = 'wsadmin'
SLOT, SERIAL, TAG = 'scsi5', 'ws-restore', 'ws-restoring'  # the data volumes use scsi1 to scsi4
KEPT_ASIDE = re.compile(r'\.(before-restore|restored)-\d{8}-\d{6}$|^\.ws-restore-')
GIB = 1024 ** 3


class RestoreError(RuntimeError):
    """The restore cannot be done; unless said otherwise nothing was changed."""


def choose(points: list[dict], spec: str) -> dict:
    """latest or a day: the newest complete point that is not the safety copy of an earlier restore."""
    usable = [p for p in points if p['complete'] and 'before-restore' not in p['tags']]
    if spec == 'latest':
        found = usable
    elif re.fullmatch(r'\d{4}-\d{2}-\d{2}', spec):
        found = [p for p in usable if p['time'].startswith(spec)]
    else:
        found = [p for p in points if len(spec) >= 4 and p['id'].startswith(spec)]
    if not found:
        raise RestoreError(f'no {"complete " if len(spec) != 8 else ""}point for --point {spec}; see bin/service points')
    return max(found, key=lambda p: p['time'])


def items_for(what: str, listing) -> list[str]:
    """The paths a --what names; listing(folder) gives the names the point holds in it."""
    def own(folder: str, name: str) -> bool:
        return not (folder in ('/home', '/library') and name == SERVICE_ACCOUNT)

    kind, _, value = what.partition(':')
    if what == 'all':
        items = [f'/{d}/{n}' for d in DISKS for n in listing(f'/{d}')
                 if own(f'/{d}', n) and not KEPT_ASIDE.search(n) and n not in ('lost+found', '.workstation-volume')]
    elif kind == 'user' and USER_RE.fullmatch(value) and value != SERVICE_ACCOUNT:
        items = [f'/{d}/{value}' for d in ('home', 'library') if value in listing(f'/{d}')]
    elif kind == 'project' and value not in ('', '.', '..') and '/' not in value:
        items = [f'/workspace/{value}'] if value in listing('/workspace') else []
    elif kind == 'path':
        parts = value.split('/')
        if (len(parts) < 3 or parts[0] or parts[1] not in DISKS or any(p in ('', '.', '..') for p in parts[2:])
                or not own(f'/{parts[1]}', parts[2])):
            raise RestoreError(f'--what {what}: a path below /home/NAME, /workspace or /library/NAME is needed')
        folder, _, name = value.rpartition('/')
        items = [value] if name in listing(folder) else []
    else:
        raise RestoreError(f'--what {what}: expected all, user:NAME, project:NAME or path:/...')
    if any('\n' in item for item in items):
        raise RestoreError('a name with a line break cannot be asked for alone; restore the folder above it')
    if not items:
        raise RestoreError(f'--what {what}: not in this point')
    return items


def _drop(pve, vmid: int) -> None:
    """Unplug the transfer disk and delete it."""
    value = pve.vm_config(vmid).get(SLOT, '')
    if f'serial={SERIAL}' not in value:
        return
    volume = value.split(',')[0]
    pve.set_config(vmid, delete=SLOT)
    for key, other in pve.vm_config(vmid).items():
        if key.startswith('unused') and other.split(',')[0] == volume:
            pve.set_config(vmid, delete=key)


def _tags(pve, vmid: int) -> list[str]:
    return [t for t in re.split(r'[;,]', pve.vm_config(vmid).get('tags', '')) if t]


def _remove_from_workstation(pve, ws: Workstation, guest) -> None:
    if f'serial={SERIAL}' in pve.vm_config(ws.vmid).get(SLOT, ''):
        if (pve.vm(ws.vmid) or {}).get('status') == 'running' and guest.transfer_mounted():
            # Proxmox would unplug a mounted disk without a word
            raise RestoreError(f'{ws.name}: the transfer disk is still mounted in the workstation; unmount '
                               f'/run/ws-restore there (or restart it) and run again')
        _drop(pve, ws.vmid)
    tags = _tags(pve, ws.vmid)
    if TAG in tags:
        pve.set_config(ws.vmid, tags=';'.join(t for t in tags if t != TAG))


def clear(cfg: Config, pve, ws: Workstation, guest) -> None:
    """Remove what an interrupted restore left. Call with the reader's lock held and the reader off."""
    _remove_from_workstation(pve, ws, guest)
    if pve.vm(cfg.backup_reader.vmid) is not None:
        _drop(pve, cfg.backup_reader.vmid)


def _restic(ws: Workstation, session, password: str, args: list[str], **kw) -> dict:
    answer = session.restic(args, password, **kw)
    if answer['code'] != 0:
        raise RestoreError(f'{ws.name}: restic {args[0]} failed (exit {answer["code"]}): '
                           f'{str(answer.get("stderr", "")).strip().splitlines()[-1:]}')
    return answer


def _listing(ws: Workstation, session, password: str, point: str):
    seen: dict = {}

    def listing(folder: str) -> list[str]:
        if folder not in seen:
            want = [f'/{d}' for d in DISKS] if folder.count('/') == 1 else [folder]
            out = _restic(ws, session, password, ['ls', '--json', point, *[f'/ws{d}' for d in want]])['stdout']
            found = {d: [] for d in want}
            for line in out.splitlines():
                node = json.loads(line)
                parent, _, name = str(node.get('path', '')).removeprefix('/ws').rpartition('/')
                if parent in found:
                    found[parent].append(name)
            seen.update(found)
        return seen[folder]
    return listing


def _check_pool(cfg: Config, pve, size_gib: int) -> None:
    """The data lands twice in the thin pool: on the transfer disk and in the workstation."""
    from .backup import POOL_ABORT, POOL_START, pool_use
    pool = pool_use(pve, cfg.defaults.storage)
    total = next(float(p['lv_size']) for p in pve.thin_pools() if 100 * float(p['used']) / float(p['lv_size']) == pool[0])
    after = pool[0] + 100 * 2 * size_gib * GIB / total
    if after > POOL_ABORT or pool[1] > POOL_START:
        raise RestoreError(f'the thin pool has no room for this restore: it would reach about {after:.0f} % data '
                           f'(limit {POOL_ABORT} %), metadata {pool[1]:.0f} %')


def _accounts(point_json: dict) -> dict:
    """Who owned what, by name: from the home folders, and from the accounts the stock-take noted."""
    users = {path[5:]: ids[0] for path, ids in point_json.get('owners', {}).items() if path.startswith('home/')}
    groups = {path[5:]: ids[1] for path, ids in point_json.get('owners', {}).items() if path.startswith('home/')}
    noted = point_json.get('stocktake', {}).get('accounts', {})
    return {'users': {**users, **noted.get('users', {})}, 'groups': {**groups, **noted.get('groups', {})}}


def _missing(left_out: list, items: list[str]) -> dict:
    """What the point does not hold below the restored paths and can be wanted again (not the caches)."""
    paths = [p for p, _, reason in left_out
             if reason != 'cache' and any(p == i or p.startswith(i + '/') for i in items)]
    return {'files': len(paths), 'paths': paths[:20]}


def _target(pve, ws: Workstation) -> None:
    """Only the workstation itself, and only while it runs."""
    if (pve.vm(ws.vmid) or {}).get('status') != 'running':
        raise RestoreError(f'{ws.name}: the VM must be running for a restore (bin/service apply)')
    if 'workstation' not in _tags(pve, ws.vmid):
        raise RestoreError(f'{ws.name}: VM {ws.vmid} is not tagged workstation; it is not touched')


def _incomplete(point: dict, document: dict, last: dict) -> dict:
    """What is known about what a point lacks: the files restic could not read only from the run that made it."""
    out = {'note': 'this point is incomplete: files may be missing from what was restored', 'tags': point['tags']}
    if last.get('point') == point['id']:
        out.update({k: last[k] for k in ('unreadable', 'unreadable_count', 'error') if k in last})
    return out


def run(cfg: Config, pve, ws: Workstation, guest, state: Path, *, what: str, spec: str, safety,
        beside: bool = False, without_safety_point: bool = False, open_session=None, stamp: str | None = None) -> dict:
    from .backup import _keep, _load, _now, _open, points
    _target(pve, ws)
    kept = None
    if not beside:  # today's state first; the old folders stay beside as well
        try:
            kept = safety()['point']
        except (RuntimeError, ConfigError, OSError) as exc:
            if not without_safety_point:
                raise RestoreError(f'{ws.name}: no point of today\'s state could be made, so nothing was restored: {exc}. '
                                   f'--without-safety-point restores anyway (what is there now is still kept beside)') from None
    stamp = stamp or time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    record = state / f'restore-{ws.name}.json'
    password = ws.repository.password.resolve()
    with (open_session or _open)(cfg, pve, ws, state, leftovers=lambda: clear(cfg, pve, ws, guest)) as session:
        _keep(record, {'result': 'running', 'time': _now()})
        try:
            out = _restore(cfg, pve, ws, guest, session, password, points(ws, session), what, spec, beside, stamp,
                           _load(state / f'backup-{ws.name}.json'))
        except Exception as exc:
            _keep(record, {'result': 'failed', 'time': _now(), 'error': str(exc)[:500]})
            raise
    _keep(record, {'result': 'done', 'time': _now()})
    return {**out, 'safety_point': kept}


def undo(pve, ws: Workstation, guest, state: Path) -> dict:
    """Swap the last restore of this workstation back; needs neither the reader nor the repository."""
    from .backup import _keep, _now
    _target(pve, ws)
    try:
        with reader.lock(state):
            done = guest.restore('undo', {})
            _keep(state / f'restore-{ws.name}.json', {'result': 'done', 'time': _now()})
    except BlockingIOError:
        raise RestoreError('another run of this service is working; undo when it ended') from None
    return done


def _restore(cfg, pve, ws, guest, session, password, found, what, spec, beside, stamp, last) -> dict:
    point = choose(found, spec)
    short = point['id']
    listing = _listing(ws, session, password, short)
    items = items_for(what, listing)
    old = [f'/{d}/{n}' for d in DISKS for n in listing(f'/{d}')  # said, not restored: each restore would double them
           if what == 'all' and KEPT_ASIDE.search(n) and not n.startswith('.ws-restore-')]
    wanted = [f'/ws{i}' for i in items]
    total = _restic(ws, session, password, ['ls', '--json', '--recursive', short, *wanted], sum=True, timeout=3600)
    document = json.loads(_restic(ws, session, password, ['dump', short, '/ws-meta/point.json'])['stdout'])
    left_out = json.loads(_restic(ws, session, password, ['dump', short, '/ws-meta/left-out.json'])['stdout'])
    size_gib = math.ceil(total['bytes'] * 1.1 / GIB) + 1
    _check_pool(cfg, pve, size_gib)
    vmid = cfg.backup_reader.vmid
    try:
        pve.set_config(vmid, **{SLOT: f'{cfg.defaults.storage}:{size_gib},serial={SERIAL}'})
        session.transfer(wanted)
        _restic(ws, session, password, ['restore', short, '--target', '/transfer', '--sparse', '--include-file',
                                        '/ws-meta/include.txt'], timeout=24 * 3600)
        session.unmount()
        pve.shutdown(vmid)  # a disk can only be handed over by a stopped VM
        pve.move_disk(vmid, SLOT, ws.vmid, SLOT)
        pve.set_config(ws.vmid, tags=';'.join([*_tags(pve, ws.vmid), TAG]))  # no snapshot is read while this runs
        try:
            done = guest.restore('apply', {'items': items, 'stamp': stamp, 'beside': beside,
                                           'accounts': _accounts(document),
                                           'expect': {'files': total['files'], 'bytes': total['bytes']}})
        finally:
            _remove_from_workstation(pve, ws, guest)
    finally:
        with contextlib.suppress(PveError, RemoteError):
            _drop(pve, vmid)  # only when it did not get to the workstation
    return {'point': short, 'point_time': point['time'], 'what': what, **done, 'files': total['files'],
            'bytes': total['bytes'], 'not_in_point': _missing(left_out, items),
            **({'old_copies_not_restored': old} if old else {}),
            **({} if point['complete'] else {'incomplete_point': _incomplete(point, document, last)})}

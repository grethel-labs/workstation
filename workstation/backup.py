"""Backups: create a repository, make a point, list the points. Restore is not built yet.

A point is made by restic in the reader VM from a snapshot of the data disks (design 5.3). It is tagged "pending"
until restic read everything, then "complete" or "incomplete"; a run that dies leaves it "pending"."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import reader, snapshot, tools
from .config import Config, SecretMissing, Workstation
from .proxmox import PveError

# restic's exit codes
NO_REPOSITORY, WRONG_PASSWORD, UNREADABLE = 10, 12, 3
# Thin pool use in percent, data and metadata: above START no snapshot is taken, above ABORT a run is stopped. The
# workstation keeps writing while the snapshot exists, and a full pool would halt every VM on the host.
POOL_START, POOL_ABORT, POLL, POOL_TRIES = 85, 90, 15, 5
RUN_TIMEOUT = 24 * 3600
META = 3  # the files of /ws-meta that are part of every point


class BackupError(RuntimeError):
    """The repository cannot be used."""


def open_sessions(cfg: Config, pve, ws: Workstation, state: Path):
    return reader.session(cfg, pve, ws.repository, reader.runner_for(cfg, state), state)


def _failed(ws: Workstation, what: str, answer: dict, password: str) -> BackupError:
    lines = answer.get('stderr', '').replace(password, '***').strip().splitlines()
    last = lines[-1] if lines else ''
    try:
        last = json.loads(last)['message']
    except (ValueError, KeyError, TypeError):
        pass
    return BackupError(f'{ws.name}: {what} failed (restic exit {answer.get("code")}): {str(last)[:300]}')


def create_repository(ws: Workstation, session) -> dict:
    """Make the repository, and its password when there is none, without ever overwriting either."""
    ref, made = ws.repository.password, False
    try:
        password = ref.resolve()
    except SecretMissing:
        if ref.kind != 'openbao':
            raise
        password, made = secrets.token_urlsafe(32), True
    probe = session.restic(['cat', 'config'], password)
    code = probe['code']
    if made:
        if code != NO_REPOSITORY:
            raise BackupError(f'{ws.name}: no password is kept at {ref}, and the address is not an empty one '
                              f'(restic exit {code}); nothing was made. If the repository exists, point '
                              f'backup.repository.password at its password.')
        from .openbao import write_secret_field
        write_secret_field(ref.bao, ref.value, password)  # kept first: a repository must never outlive its password
        if ref.resolve() != password:
            raise BackupError(f'{ws.name}: {ref} does not return the password just written; no repository was made')
    if code == NO_REPOSITORY:
        answer = session.restic(['init'], password)
        if answer['code'] != 0:
            raise _failed(ws, 'creating the repository', answer, password)
        state = 'created'
    elif code == 0:
        state = 'exists already'
    elif code == WRONG_PASSWORD:
        raise BackupError(f'{ws.name}: the repository exists and {ref} is not its password; nothing was changed')
    else:
        raise _failed(ws, 'reaching the repository', probe, password)
    return {'repository': state, **({'password': 'made and kept in OpenBao'} if made else {})}


def points(ws: Workstation, session) -> list[dict]:
    """The backup points of this workstation, oldest first."""
    password = ws.repository.password.resolve()
    answer = session.restic(['snapshots', '--json', '--host', ws.name], password)
    if answer['code'] == NO_REPOSITORY:
        raise BackupError(f'{ws.name}: the repository does not exist yet; create it with backup --create-repository')
    if answer['code'] != 0:
        raise _failed(ws, 'listing the points', answer, password)
    found = [s for s in json.loads(answer['stdout'] or '[]') if s.get('hostname') == ws.name]
    return [{'id': s['short_id'], 'time': s['time'], 'tags': s.get('tags') or [], 'complete': 'complete' in (s.get('tags') or []),
             **({'added_bytes': s['summary']['data_added']} if 'data_added' in s.get('summary', {}) else {})}
            for s in sorted(found, key=lambda s: s['time'])]


# --- one run ----------------------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _keep(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix('.part')
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
        json.dump(document, f)
    os.replace(part, path)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def last_run(state: Path, name: str, kind: str = 'backup') -> dict:
    """How the last run (backup or restore) of this workstation ended, as this caller saw it. A run that says "running" while nothing
    holds the reader's lock died without saying how it ended."""
    record = _load(state / f'{kind}-{name}.json')
    if record.get('result') == 'running':
        with contextlib.suppress(BlockingIOError), reader.lock(state):
            record['result'] = 'unfinished'
    return record


def pool_use(pve, storage: str) -> tuple[float, float]:
    """(data, metadata) of the thin pool behind the storage, in percent."""
    found = next((s for s in pve.storages() if s.get('storage') == storage), {})
    if found.get('type') != 'lvmthin':
        raise BackupError(f'backups are only possible on LVM-thin storage; {storage} is {found.get("type", "unknown")}')
    pool = next((p for p in pve.thin_pools()
                 if p.get('vg') == found.get('vgname') and p.get('lv') == found.get('thinpool')), None)
    if pool is None:
        raise BackupError(f'the node does not report the thin pool of storage {storage}; nothing was done')
    return (100 * float(pool['used']) / float(pool['lv_size']),
            100 * float(pool['metadata_used']) / float(pool['metadata_size']))


def _room(pve, storage: str, limit: int) -> None:
    data, metadata = pool_use(pve, storage)
    if data > limit or metadata > limit:
        raise BackupError(f'the thin pool of {storage} is too full for a snapshot: data {data:.0f} %, metadata '
                          f'{metadata:.0f} % (limit {limit} %)')


def _watched(cfg: Config, pve, work, poll: float):
    """Run work while the thin pool is watched; when it gets too full, stop the reader, which ends the run and
    releases the snapshot."""
    result: list = []

    def go() -> None:
        try:
            result.append((True, work()))
        except BaseException as exc:  # noqa: B036 (handed to the caller's thread)
            result.append((False, exc))

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    failures = 0
    while True:
        thread.join(poll)
        if not thread.is_alive():
            break
        try:
            _room(pve, cfg.defaults.storage, POOL_ABORT)
            failures = 0
            continue
        except PveError as exc:
            failures += 1
            if failures < POOL_TRIES:
                continue
            why = f'the thin pool can no longer be asked: {exc}'
        except BackupError as exc:
            why = str(exc)
        with contextlib.suppress(PveError):
            pve.shutdown(cfg.backup_reader.vmid)
        thread.join(300)
        raise BackupError(f'the run was aborted and the snapshot released; {why}')
    ok, value = result[0]
    if not ok:
        raise value
    return value


def _stocktake(pve, ws: Workstation, guest, state: Path) -> dict:
    """What to leave out. A stopped VM cannot be asked: the last answer is used, and the reader checks every
    exclusion against the snapshot anyway."""
    from .guest import stocktake_request
    kept = state / f'stocktake-{ws.name}.json'
    if (pve.vm(ws.vmid) or {}).get('status') != 'running':
        return _load(kept)
    report = guest.stocktake({**stocktake_request(ws), 'full': True})
    _keep(kept, report)
    return report


def _point(cfg: Config, ws: Workstation, report: dict, taken: dict) -> dict:
    """point.json without what the reader adds: no secret and no reference to one."""
    return {
        'format': 1, 'workstation': ws.name, 'time': _now(), 'frozen': taken['frozen'], 'disks': taken['disks'],
        'versions': {'image': cfg.defaults.image, 'restic': tools.PINS['restic']['url'].rsplit('/', 2)[-2]},
        'config': {'cores': ws.cores, 'memory_mib': ws.memory_mib, 'disk_gib': ws.disk_gib,
                   'users': [u.name for u in ws.users], 'bundles': ws.bundles,
                   'apps': [a.get('id') for a in ws.apps], 'volumes': sorted(ws.volumes)},
        'stocktake': {k: v for k, v in report.items() if k != 'excluded'},
    }


def _restic_backup(cfg: Config, ws: Workstation, session, password: str, report: dict, taken: dict,
                   tags: tuple = ()) -> dict:
    facts = session.prepare_point({'disks': taken['disks'], 'excluded': report.get('excluded', []),
                                   'point': _point(cfg, ws, report, taken)})
    answer = session.restic(['backup', '--json', '--quiet', '--host', ws.name, '--ignore-inode', '--tag', 'pending', *[x for t in tags for x in ('--tag', t)],
                             '--exclude-file', '/ws-meta/exclude.txt', '/ws-meta',
                             *[f'/ws/{d}' for d in taken['disks']]], password, timeout=RUN_TIMEOUT)
    if answer['code'] not in (0, UNREADABLE):
        raise _failed(ws, 'the backup', answer, password)
    summary = {}
    for line in answer['stdout'].splitlines():
        with contextlib.suppress(ValueError):
            message = json.loads(line)
            if message.get('message_type') == 'summary':
                summary = message
    if not summary.get('snapshot_id'):
        raise BackupError(f'{ws.name}: restic reported no point')
    count, expected = summary.get('total_files_processed'), facts['files'] + META
    complete = answer['code'] == 0 and count == expected
    tag = 'complete' if complete else 'incomplete'
    tagged = session.restic(['tag', '--add', tag, '--remove', 'pending', summary['snapshot_id']], password)
    if tagged['code'] != 0:
        raise _failed(ws, 'marking the point', tagged, password)
    listed = session.restic(['snapshots', '--json', '--host', ws.name], password)
    found = json.loads(listed['stdout'] or '[]')
    point = max(found, key=lambda s: s['time'], default={}).get('short_id')
    return {'result': tag, 'point': point, **(_growth(ws, session, password, found) if 'scheduled' in tags else {}), 'frozen': taken['frozen'], 'files': facts['files'], 'bytes': facts['bytes'],
            'added_bytes': summary.get('data_added'), 'left_out': facts['left_out'],
            **({'notes': notes} if (notes := _notes(report)) else {}),
            'backed_up_after_all': facts['backed_up_after_all'],
            'unreadable': [x.removeprefix('/ws') for x in answer.get('unreadable', [])],
            'unreadable_count': answer.get('unreadable_count', 0),
            **({'error': f'restic read {count} files, the snapshot holds {expected}'}
               if answer['code'] == 0 and not complete else {})}


def _notes(report: dict) -> list[str]:
    """What the stock-take has to say about a person's settings; its own words, no value of theirs."""
    return [f'{name}: {x}' for name, r in sorted(report.get('people', {}).items()) for x in r.get('notes', [])]


def _growth(ws: Workstation, session, password: str, found: list[dict]) -> dict:
    """How many points the schedule keeps and how large the repository is, for health. Never fails a backup."""
    from .retention import decide
    out = {}
    with contextlib.suppress(Exception):
        points = [{'id': s['short_id'], 'time': s['time'], 'tags': s.get('tags') or [],
                   'complete': 'complete' in (s.get('tags') or [])} for s in found]
        out['scheduled_points'] = sum(p['complete'] and 'scheduled' in p['tags'] for p in points)
        out['over_rules'] = sum(not d['keep'] for d in decide(points, datetime.now(timezone.utc), ws.backup_retention))
    with contextlib.suppress(Exception):
        answer = session.restic(['stats', '--mode', 'raw-data', '--json'], password)
        out['repository_bytes'] = int(json.loads(answer['stdout'])['total_size'])
    return out


def run(cfg: Config, pve, host, ws: Workstation, guest, state: Path, open_session=None, disks=snapshot.disks,
        poll: float = POLL, tags: tuple = ()) -> dict:
    """Make one backup point of this workstation and keep how it went for health."""
    record = state / f'backup-{ws.name}.json'
    before = _load(record).get('last_complete')
    _note(state, record, {'result': 'running', 'time': _now(), 'last_complete': before})
    try:
        out = _run(cfg, pve, host, ws, guest, state, open_session or _open, disks, poll, tags)
    except Exception as exc:
        _note(state, record, {'result': 'failed', 'time': _now(), 'error': str(exc)[:500], 'last_complete': before})
        raise
    out['time'] = _now()
    _keep(record, {**out, 'last_complete': out['time'] if out['result'] == 'complete' else before})
    return out


def _note(state: Path, record: Path, document: dict) -> None:
    """Keep how this run goes, unless another run holds the reader: then the record is that run's."""
    with contextlib.suppress(BlockingIOError), reader.lock(state):
        _keep(record, document)


def _open(cfg: Config, pve, ws: Workstation, state: Path, leftovers=None):
    return reader.session(cfg, pve, ws.repository, reader.runner_for(cfg, state), state, leftovers=leftovers)


def _run(cfg, pve, host, ws, guest, state, open_session, disks, poll, tags) -> dict:
    if pve.vm(ws.vmid) is None:
        raise BackupError(f'{ws.name}: the VM does not exist')
    storage = cfg.defaults.storage
    _room(pve, storage, POOL_START)
    password = ws.repository.password.resolve()
    from . import restore

    def leftovers() -> None:
        snapshot.clear(cfg, pve, host, ws)
        restore.clear(cfg, pve, ws, guest)  # no restore runs now: this run holds the reader's lock

    with open_session(cfg, pve, ws, state, leftovers=leftovers) as session:
        probe = session.restic(['cat', 'config'], password)
        if probe['code'] == NO_REPOSITORY:
            raise BackupError(f'{ws.name}: the repository does not exist yet; create it with backup --create-repository')
        if probe['code'] != 0:
            raise _failed(ws, 'reaching the repository', probe, password)
        session.restic(['unlock'], password)  # only locks whose process is gone: what a killed run left
        report = _stocktake(pve, ws, guest, state)
        _room(pve, storage, POOL_START)  # hashing for the stock-take takes a while
        with disks(cfg, pve, host, ws, session, guest) as taken:
            return _watched(cfg, pve, lambda: _restic_backup(cfg, ws, session, password, report, taken, tags), poll)

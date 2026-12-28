"""Which backup points stay (design 5.4), and the check of the repository.

Both run only when asked for by their own command, never as part of a backup."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config, Workstation

KEEP = {'daily': 7, 'weekly': 4, 'monthly': 6}
NEWEST = 2                      # complete points that stay whatever the numbers say
RESTORE_DAYS = DEAD_DAYS = 30   # safety points of a restore; points that did not finish
SKEW = timedelta(hours=1)
PARTS = 12                      # the check reads one of these each time
TIMEOUT = 24 * 3600
DAMAGED = 1                     # restic check: it found errors (other codes: it could not check)
PERIODS = {'daily': lambda t: t.date(), 'weekly': lambda t: t.isocalendar()[:2], 'monthly': lambda t: (t.year, t.month)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _time(text: str) -> datetime:
    """restic writes nine digits after the second, which older Pythons do not read."""
    found = datetime.fromisoformat(re.sub(r'\.\d+', '', text).replace('Z', '+00:00'))
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def decide(points: list[dict], now: datetime, keep: dict) -> list[dict]:
    """Every point with whether it stays and why. Counted are days, weeks and months that have points, so time
    passing without backups removes nothing."""
    newest_first = sorted(points, key=lambda p: p['time'], reverse=True)
    complete = [p for p in newest_first if p['complete']]
    normal = [p for p in complete if 'before-restore' not in p['tags']]
    protected = {p['id'] for p in (normal[:NEWEST] or complete[:1])}
    periods: dict[str, list[str]] = {}
    for name, bucket in PERIODS.items():
        seen: set = set()
        for p in normal:
            key = bucket(_time(p['time']))
            if 'scheduled' in p['tags'] and key not in seen and len(seen) < keep[name]:
                seen.add(key)
                periods.setdefault(p['id'], []).append(name)
    out = []
    for p in newest_first:
        age = now - _time(p['time'])
        newer = sum(1 for other in normal if other['time'] > p['time'])
        stays = True
        if p['id'] in protected:
            why = 'one of the newest complete points'
        elif 'before-restore' in p['tags']:
            stays = age <= timedelta(days=RESTORE_DAYS)
            why = f'made before a restore, kept {RESTORE_DAYS} days'
        elif 'scheduled' not in p['tags']:
            why = 'made by hand'
        elif not p['complete']:
            stays = not (age > timedelta(days=DEAD_DAYS) and newer >= NEWEST)
            why = f'incomplete, removed after {DEAD_DAYS} days when {NEWEST} newer complete points exist'
        else:
            stays = p['id'] in periods
            why = f'kept {" and ".join(periods[p["id"]])}' if stays else \
                f'beyond {keep["daily"]} days, {keep["weekly"]} weeks, {keep["monthly"]} months'
        out.append({'id': p['id'], 'time': p['time'], 'tags': p['tags'], 'keep': stays, 'why': why})
    return out[::-1]


def clock_problem(points: list[dict], now: datetime, reader_now: datetime, last: str | None) -> str | None:
    """Why the ages cannot be trusted, or None."""
    if abs(now - reader_now) > SKEW:
        return f'the clocks of this machine and the reader VM differ: {now:%F %R} and {reader_now:%F %R} UTC'
    if any(_time(p['time']) - now > SKEW for p in points):
        return 'a point lies in the future'
    if last and _time(last) - now > SKEW:
        return f'the clock went back since the last run ({last})'
    return None


def _record(state: Path, ws: Workstation, kind: str) -> Path:
    """What is known about a repository, also when several workstations share it."""
    return state / f'{kind}-{hashlib.sha256(ws.repository.url.encode()).hexdigest()[:16]}.json'


def last_check(state: Path, ws: Workstation) -> dict:
    from .backup import _load
    return _load(_record(state, ws, 'check'))


def _call(ws: Workstation, session, password: str, args: list[str], **kw) -> dict:
    from .backup import _failed
    answer = session.restic(args, password, **kw)
    if answer['code'] != 0:
        raise _failed(ws, f'restic {args[0]}', answer, password)
    return answer


def run(cfg: Config, pve, ws: Workstation, state: Path, *, apply: bool, open_session=None) -> dict:
    """List what the rules remove; with apply, remove exactly the points listed and free their space."""
    from .backup import _keep, _load, _open
    password = ws.repository.password.resolve()
    with (open_session or _open)(cfg, pve, ws, state) as session:
        answer = _call(ws, session, password, ['snapshots', '--json', '--host', ws.name])
        found = [s for s in json.loads(answer['stdout'] or '[]') if s.get('hostname') == ws.name]
        points = [{'id': s['short_id'], 'time': s['time'], 'tags': s.get('tags') or [],
                   'complete': 'complete' in (s.get('tags') or []),
                   'added_bytes': (s.get('summary') or {}).get('data_added', 0)} for s in found]
        now = _now()
        record = _record(state, ws, f'retention-{ws.name}')
        listed = decide(points, now, ws.backup_retention)
        hand = [d['id'] for d in listed if d['why'] == 'made by hand']
        remove = [d['id'] for d in listed if not d['keep']]
        refused = clock_problem(points, now, datetime.fromtimestamp(session.now(), timezone.utc),
                                _load(record).get('time'))
        if not refused and last_check(state, ws).get('damaged'):
            refused = 'the last check found the repository damaged; nothing is removed until a check passes'
        out = {'points': listed, 'remove': [] if refused else remove, 'removed': 0,
               'by_hand': {'points': len(hand), 'added_bytes': sum(p['added_bytes'] for p in points if p['id'] in hand)},
               **({'refused': refused} if refused else {})}
        if refused:
            return out
        _keep(record, {'time': now.isoformat()})
        if apply:
            _call(ws, session, password, ['unlock'])  # only locks whose process is gone
            if remove:
                _call(ws, session, password, ['forget', *remove])
                out['removed'] = len(remove)
            _call(ws, session, password, ['prune'], timeout=TIMEOUT)  # also finishes one that was cut off
        return out


def _finding(stderr: str) -> str:
    """restic ends with advice; say the lines that name what is wrong."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    named = [line for line in lines if re.search(r'(?i)error|fatal|does not match|damaged|missing', line)]
    return '; '.join(named[:2] + named[2:][-1:] or lines[-3:])[-500:]


def check(cfg: Config, pve, ws: Workstation, state: Path, open_session=None) -> dict:
    """The structure of the repository and one twelfth of its data: the part that waited longest, or one that
    failed before."""
    from .backup import _keep, _now as stamp, _open
    password = ws.repository.password.resolve()
    known = last_check(state, ws)
    parts, damaged = known.get('parts', {}), known.get('damaged', [])
    part = damaged[0] if damaged else min(range(1, PARTS + 1), key=lambda k: (parts.get(str(k), ''), k))
    with (open_session or _open)(cfg, pve, ws, state) as session:
        _call(ws, session, password, ['unlock'])
        answer = session.restic(['check', f'--read-data-subset={part}/{PARTS}'], password, timeout=TIMEOUT)
    out = {'result': 'ok', 'time': stamp(), 'part': part}
    if answer['code'] == 0:
        parts[str(part)] = _now().isoformat()
        damaged = [k for k in damaged if k != part]
    else:
        out['result'] = 'damaged' if answer['code'] == DAMAGED else 'failed'
        out['error'] = _finding(str(answer.get('stderr', '')).replace(password, '***'))
        if out['result'] == 'damaged' and part not in damaged:
            damaged.append(part)
    if damaged and out['result'] == 'ok':
        out['still_damaged'] = damaged
    _keep(_record(state, ws, 'check'), {**out, 'parts': parts, 'damaged': damaged,
                                        **({'error': out.get('error') or known.get('error')} if damaged else {})})
    return out

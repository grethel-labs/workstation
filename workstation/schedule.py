"""`backup --due`: what a timer runs, usually once an hour. It decides whether a point is due, waits while someone
streams, looks after the repository, and says when no complete point was made for too long."""
from __future__ import annotations

import contextlib
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .backup import _keep, _load, last_run
from .verify import record as test_record

RETRY = timedelta(hours=4)          # after a backup that failed or was incomplete
DEFER_LIMIT = timedelta(hours=36)   # older than this, a stream no longer puts the backup off
SILENT = timedelta(days=1)          # no timer run for this long: health says so
RETENTION_EVERY, CHECK_EVERY, NOTIFY_EVERY = timedelta(days=7), timedelta(days=30), timedelta(days=1)
TEST_EVERY, TEST_MISSING = timedelta(days=7), timedelta(days=14)
RETENTION_FROM, CHECK_FROM = 7, 3   # complete scheduled points before the first run
MANY_OVER, GROWN = 14, 2 ** 30      # with retention off: points over the rules, or a doubled repository (and 1 GiB)


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace('Z', '+00:00')) if text else None


def _occurrence(at: str, now: datetime) -> datetime:
    """The newest moment `at` (local time of this machine) that is not in the future."""
    hour, minute = map(int, at.split(':'))
    today = now.astimezone().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today if today <= now else today - timedelta(days=1)


def _record(state: Path, name: str) -> Path:
    return state / f'schedule-{name}.json'


def overdue_days(ws, state: Path, now: datetime) -> int | None:
    """Whole days without a complete point, when that is more than the plan allows."""
    since = _time(last_run(state, ws.name).get('last_complete')) or _time(_load(_record(state, ws.name)).get('first_seen'))
    if since is None or now - since <= timedelta(days=ws.backup_schedule['max_age_days']):
        return None
    return (now - since).days


def tick(ws, state: Path, *, now: datetime, backup, busy, retention, check, restore_test, post) -> dict:
    """One run of the timer for one workstation. `backup` makes a scheduled point, `busy` says whether someone
    streams, `retention` and `check` look after the repository, `restore_test` proves the newest point,
    `post(url, body)` reaches the webhook."""
    plan, path = ws.backup_schedule, _record(state, ws.name)
    memory = _load(path)
    memory.setdefault('first_seen', now.isoformat())
    memory['checked'] = now.isoformat()
    _keep(path, memory)
    out: dict = {'failed': []}
    last = last_run(state, ws.name)
    complete = _time(last.get('last_complete'))
    if complete and complete >= _occurrence(plan['at'], now):
        out['backup'] = 'not due'
    elif last.get('result') == 'running':
        out['backup'] = 'running already'
    elif last.get('result') in ('failed', 'incomplete', 'unfinished') and now - _time(last['time']) < RETRY:
        out['backup'] = 'waiting after a failure'
    else:
        in_use = False
        with contextlib.suppress(Exception):  # an unanswered question must not cost a backup
            in_use = bool(busy())
        if in_use and complete and now - complete <= DEFER_LIMIT:
            out['backup'] = 'deferred: in use'
        else:
            if in_use:
                out['while_in_use'] = True
            _back_up(ws, memory, out, now, backup, retention, check, restore_test)
    if days := overdue_days(ws, state, now):
        out['overdue_days'] = days
    if 'webhook' in plan:
        _tell(ws, memory, out, now, post)
    _keep(path, memory)
    return out


def _back_up(ws, memory: dict, out: dict, now: datetime, backup, retention, check, restore_test) -> None:
    try:
        made = backup()
    except Exception as exc:
        out['backup'] = 'failed'
        out['failed'].append(f'backup: {exc}')
        return
    out['backup'], out['point'] = made['result'], made.get('point')
    if made['result'] != 'complete':
        out['failed'].append('backup: the point is incomplete')
        return
    for key in ('scheduled_points', 'over_rules', 'repository_bytes'):
        if made.get(key) is not None:
            memory[key] = made[key]
    if made.get('repository_bytes') is not None:
        memory.setdefault('first_bytes', made['repository_bytes'])
    points = memory.get('scheduled_points', 0)
    due = [('retention', retention, RETENTION_EVERY, RETENTION_FROM if ws.backup_schedule['retention'] else None),
           ('check', check, CHECK_EVERY, CHECK_FROM),
           ('restore_test', restore_test, TEST_EVERY, 1 if ws.backup_schedule['restore_test'] else None)]
    for name, work, every, needed in due:
        if name == 'restore_test' and 'retention' in out:  # not in the run that removes points
            continue
        last = _time(memory.get(f'last_{name}'))
        if needed is None or points < needed or (last and now - last < every):
            continue
        try:
            done = out[name] = work()
        except Exception as exc:
            out['failed'].append(f'{name}: {exc}')
            continue
        if done.get('refused') or done.get('still_damaged') or done.get('result', 'ok') not in ('ok', 'empty'):
            out['failed'].append(f'{name}: {done.get("refused") or done.get("error") or "the repository is damaged"}')
        if not done.get('refused'):
            memory[f'last_{name}'] = now.isoformat()


def _tell(ws, memory: dict, out: dict, now: datetime, post) -> None:
    """Once a day while overdue, once when it is good again. The message names no path, file or address."""
    days, told = out.get('overdue_days'), memory.get('notified') or {}
    if days:
        if told.get('state') == 'overdue' and now - _time(told['time']) < NOTIFY_EVERY:
            return
        body = {'service': 'workstation', 'workstation': ws.name, 'state': 'overdue', 'days': days}
    elif told.get('state') == 'overdue':
        body = {'service': 'workstation', 'workstation': ws.name, 'state': 'ok'}
    else:
        return
    try:
        url = ws.backup_schedule['webhook'].resolve()
        if not url.startswith('https://'):
            raise ValueError('not https')
        post(url, body)
    except Exception as exc:  # the text of the error may hold the address, which is a secret
        out['failed'].append(f'webhook: not delivered ({type(exc).__name__})')
        return
    memory['notified'] = {'state': body['state'], 'time': now.isoformat()}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post(url: str, body: dict) -> None:
    request = urllib.request.Request(url, json.dumps(body).encode(), {'Content-Type': 'application/json'})
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=20):
        pass


def problems(ws, state: Path, now: datetime | None = None) -> list[str]:
    """What health says about the plan."""
    now = now or datetime.now(timezone.utc)
    memory = _load(_record(state, ws.name))
    if not memory.get('checked'):
        return [f'{ws.name}: the scheduled backup has never run here (is the timer enabled?)']
    out = []
    if days := overdue_days(ws, state, now):
        out.append(f'{ws.name}: no complete backup for {days} days')
    if now - _time(memory['checked']) > SILENT:
        out.append(f'{ws.name}: the backup timer has not run since {memory["checked"][:16]}Z')
    if ws.backup_schedule['restore_test']:
        test = test_record(state, ws.name)
        passed = _time(test.get('passed')) or _time(memory.get('first_seen'))
        if test.get('result') == 'failed':
            out.append(f'{ws.name}: the last restore test failed: {test.get("error")}')
        elif passed and now - passed > TEST_MISSING:
            out.append(f'{ws.name}: no restore test passed for {(now - passed).days} days')
    if not ws.backup_schedule['retention']:
        over, size, first = (memory.get(k, 0) for k in ('over_rules', 'repository_bytes', 'first_bytes'))
        grown = first and size >= 2 * first and size - first >= GROWN
        if over >= MANY_OVER or grown:
            what = f'{over} points are over the retention rules' if over >= MANY_OVER else \
                f'the repository has grown from {first // 2 ** 20} MiB to {size // 2 ** 20} MiB'
            out.append(f'{ws.name}: {what}; nothing is removed while backup.schedule.retention is off')
    return out

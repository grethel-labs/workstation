"""Command line: ./bin/service OPERATION --config PATH [--format human|json] [--only NAME] [--yes]."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from dataclasses import replace

from . import apply as ops
from . import backup as backups
from .config import USER_RE, ConfigError, load_config
from .plan import describe, render
from .proxmox import ProxmoxClient, PveError
from .reader import ReaderError
from .snapshot import SnapshotError
from . import restore as restores
from . import retention, schedule, verify
from .ssh import HostHelper, RemoteError, SshRunner

NAME = 'workstation'
CLIENT_NAME_RE = re.compile(r'[A-Za-z0-9 ._-]{1,40}')
OPERATIONS = ('validate', 'plan', 'apply', 'status', 'health', 'mood', 'console', 'moonlight', 'restarts', 'bookmarks', 'vault-password', 'backup', 'points', 'restore', 'retention', 'check', 'upgrade', 'destroy')
OK, FAILED, INVALID, NOT_IMPLEMENTED, UNSUPPORTED = 0, 1, 2, 3, 4


def emit(result: dict, fmt: str) -> None:
    if fmt == 'json':
        print(json.dumps(result, sort_keys=True))
        return
    print(f"{result['operation']}: {result['result']}" + (f" - {result['error']}" if 'error' in result else ''))
    for step in result.get('steps', []):
        print(f'  {step}' if isinstance(step, str) else f'  {step["target"]}: {step["text"]}')
    for problem in result.get('problems', []):
        print(f'  problem: {problem}')
    if result['result'] == 'dry_run':
        for name, report in result['workstations'].items():
            print(f'  {name}')
            for line in report_lines(report):
                print(f'    {line}')
        return
    for name, ws in result.get('workstations', {}).items() if isinstance(result.get('workstations'), dict) else []:
        print(f'  {name}: ' + ', '.join(f'{k}={v}' for k, v in ws.items() if k != 'browser'))
        for b in ws.get('browser', []) or []:
            print(f'    browser {b["user"]}: {b["url"]} (certificate SHA-256 {b.get("fingerprint")})')
    if result.get('kiosk'):
        print(f"  kiosk: {result['kiosk']}")


def _size(n: int) -> str:
    for unit, factor in (('GiB', 1024 ** 3), ('MiB', 1024 ** 2), ('KiB', 1024)):
        if n >= factor:
            return f'{n / factor:.1f} {unit}'
    return f'{n} bytes'


LEFT_OUT = {'excluded': 'your choice (backup.exclude)', 'loadable': 'can be loaded again', 'cache': 'caches'}


def report_lines(report: dict) -> list[str]:
    """The dry run as text: sums; names only of public things, chosen paths and large unknown folders."""
    lines = []
    shared = [('shared folders', report['shared'])] if 'shared' in report else []
    for person, r in [*sorted(report.get('people', {}).items()), *shared]:
        lines.append(f'{person}:')
        if 'error' in r:
            lines.append(f'  {r["error"]}')
            continue
        size, files = r['totals']['backup']
        lines.append(f'  backed up {_size(size)} in {files} files')
        for reason, text in LEFT_OUT.items():
            size, files = r['totals'][reason]
            if files:
                lines.append(f'  left out {_size(size)} in {files} files: {text}')
        lines += [f'    {" ".join(filter(None, (x["kind"], x["name"])))}: {_size(x["bytes"])}, {x["evidence"]}' for x in r['listed']]
        lines += [f'    chosen: {x["path"]} ({_size(x["bytes"])})' for x in r['named']]
        lines += [f'  {x}' for x in r.get('notes', [])]
        lines += [f'  not recognised, over 5 GiB, backed up: {x["path"]} ({_size(x["bytes"])})' for x in r['large']]
        if r.get('unreadable'):
            lines.append(f'  could not be read: {r["unreadable"]} (backed up)')
        if r.get('truncated'):
            lines.append('  too many files or folders too deep: the rest was not looked at and is backed up')
    lines += [f'not looked at (a link or a file beside the folders), backed up: {x}' for x in report.get('not_looked_at', [])]
    return [printable(line) for line in lines]


def printable(text: str) -> str:
    """Names are chosen by the people of a workstation: show what a terminal would act on, or cannot write, escaped."""
    return ''.join(c if c.isprintable() else c.encode('unicode_escape').decode('ascii') for c in text)


def _sources(app: dict) -> list[str]:
    from .config import chrome_sources
    return chrome_sources(app)


def state_dir(cfg) -> Path:
    base = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
    return base / 'workstation' / cfg.environment


def default_factories(cfg):
    from .guest import Guest
    pve = ProxmoxClient(cfg.proxmox)
    host = None
    if cfg.proxmox.host_channel is not None:
        ch = cfg.proxmox.host_channel
        host = HostHelper(SshRunner(ch.address, 'root', ch.key, ch.known_host, state_dir(cfg)))

    def guest(ws):
        return Guest(SshRunner(ws.address, 'wsadmin', cfg.provisioning.ssh_key, None, state_dir(cfg)))
    return pve, host, guest


def _due(cfg, pve, host, guest, args, base) -> int:
    """`backup --due`: one run of the timer. One workstation that fails does not stop the next."""
    from datetime import datetime, timezone
    state, out, failed = state_dir(cfg), {}, []
    for ws in cfg.workstations:
        def busy(ws=ws) -> bool:
            st = pve.vm(ws.vmid)
            if not (st and st.get('status') == 'running'):
                return False
            now = guest(ws).busy()
            # the kiosk of the host shows its desktop all the time: that is no person waiting for the picture
            kiosk = cfg.host_display is not None and cfg.host_display.workstation == ws.name
            return bool(now.get('moonlight') or (now.get('browser') and not kiosk))
        done = schedule.tick(
            ws, state, now=datetime.now(timezone.utc), busy=busy, post=schedule.post,
            backup=lambda ws=ws: backups.run(cfg, pve, host, ws, guest(ws), state, tags=('scheduled',)),
            retention=lambda ws=ws: retention.run(cfg, pve, ws, state, apply=True),
            check=lambda ws=ws: retention.check(cfg, pve, ws, state),
            restore_test=lambda ws=ws: verify.run(cfg, pve, ws, state))
        if 'retention' in done:  # the list of points is long; what a timer's log needs is how many went
            done['retention'] = {k: v for k, v in done['retention'].items() if k in ('removed', 'refused')}
        out[ws.name] = done
        failed += [f'{ws.name}: {text}' for text in done['failed']]
    emit({**base, 'result': 'failed' if failed else 'applied', 'workstations': out,
          **({'problems': failed, 'error': '; '.join(failed)} if failed else {})}, args.format)
    return FAILED if failed else OK


def main(argv: list[str] | None = None, factories=None) -> int:
    parser = argparse.ArgumentParser(prog='service')
    parser.add_argument('operation', choices=OPERATIONS)
    parser.add_argument('--config', required=True)
    parser.add_argument('--format', choices=('human', 'json'), default='human')
    parser.add_argument('--only', metavar='NAME', help='limit to one workstation')
    parser.add_argument('--yes', action='store_true', help='confirm destroy')
    parser.add_argument('--list', action='store_true', help='moonlight: paired clients, console holder, Sunshine state')
    parser.add_argument('--pair', metavar='NAME', help='moonlight: accept the pending pairing as NAME (the PIN comes on stdin)')
    parser.add_argument('--unpair', metavar='NAME', help='moonlight: remove the paired client NAME')
    parser.add_argument('--delete-volumes', action='store_true',
                        help='destroy: also delete the data volumes (otherwise they are kept with a holder VM)')
    parser.add_argument('--user', metavar='NAME', help='vault-password: the user whose master password is shown')
    parser.add_argument('--dry-run', action='store_true', help='backup: show what would be backed up and left out')
    parser.add_argument('--create-repository', action='store_true',
                        help='backup: make the repository (and, with OpenBao, its password) if it does not exist')
    parser.add_argument('--point', default='latest', metavar='WHICH', help='restore: latest, a day (YYYY-MM-DD) or a point id')
    parser.add_argument('--what', help='restore: all, user:NAME, project:NAME or path:/home/...')
    parser.add_argument('--beside', action='store_true', help="restore: put it beside today's version, change nothing")
    parser.add_argument('--undo', action='store_true', help='restore: swap the last restore back')
    parser.add_argument('--reload-only', action='store_true',
                        help='restore: only fetch again what the point left out and is missing; replaces nothing')
    parser.add_argument('--scheduled', action='store_true',
                        help='backup: this point comes from a schedule, so retention may remove it later')
    parser.add_argument('--restore-test', action='store_true',
                        help='check: restore the point to a throwaway disk and check what comes back (--point)')
    parser.add_argument('--due', action='store_true',
                        help='backup: what a timer runs: make a scheduled point if one is due (backup.schedule)')
    parser.add_argument('--without-safety-point', action='store_true',
                        help="restore even when no point of today's state can be made (the old folders stay either way)")
    parser.add_argument('--now', action='store_true',
                        help='restarts: restart what waits, even with someone connected (needs --only)')
    parser.add_argument('--force', action='store_true', help='console: switch even while the holder streams with Moonlight')
    parser.add_argument('--set', metavar='MOOD', help='mood: the mood to show now (an id of guest/moods.json)')
    args = parser.parse_args(argv)
    base = {'operation': args.operation, 'service': NAME}
    try:
        cfg = load_config(args.config)
        cfg, kiosk_in_scope = ops.scoped(cfg, args.only)
    except ConfigError as exc:
        emit({**base, 'result': 'invalid_config', 'error': str(exc)}, args.format)
        return INVALID
    except KeyError:
        emit({**base, 'result': 'invalid_config', 'error': f'--only: no workstation named {args.only}'}, args.format)
        return INVALID
    if args.operation == 'validate':
        emit({**base, 'result': 'valid', 'workstations': len(cfg.workstations)}, args.format)
        return OK
    if args.operation == 'vault-password':
        from .vault import vault_password
        if not args.only or not args.user:
            emit({**base, 'result': 'invalid_config', 'error': 'vault-password needs --only WORKSTATION and --user NAME'}, args.format)
            return INVALID
        if args.format == 'json':
            emit({**base, 'result': 'invalid_config', 'error': 'vault-password prints a secret: use the human format'}, 'human')
            return INVALID
        try:
            password, created = vault_password(cfg, args.only, args.user)
        except ConfigError as exc:
            emit({**base, 'result': 'failed', 'error': str(exc)}, args.format)
            return FAILED
        print(password)
        print(('Made just now. ' if created else '') + 'This is the master password of the password manager: set it at the '
              'first single sign-on login, then keep it only in OpenBao.', file=sys.stderr)
        return OK
    create = args.operation == 'backup' and args.create_repository and not args.dry_run
    make = args.operation == 'backup' and not args.dry_run and not create
    if args.restore_test and args.operation != 'check':
        emit({**base, 'result': 'invalid_config', 'error': '--restore-test goes with check'}, args.format)
        return INVALID
    if args.due and (not make or args.scheduled):
        emit({**base, 'result': 'invalid_config', 'error': '--due goes with backup alone'}, args.format)
        return INVALID
    if args.reload_only and (args.operation != 'restore' or args.undo or args.beside):
        emit({**base, 'result': 'invalid_config', 'error': '--reload-only goes with restore --what alone'}, args.format)
        return INVALID
    if args.operation == 'restore':
        missing = ('--only NAME' if not args.only else
                   '' if args.undo else
                   '--what all|user:NAME|project:NAME|path:/...' if not args.what else
                   '--yes (it replaces what is there; the old folders stay beside). --beside changes nothing' if not (
                       args.yes or args.beside or args.reload_only) else '')
        if missing:
            emit({**base, 'result': 'invalid_config', 'error': f'restore needs {missing}'}, args.format)
            return INVALID
    if args.operation == 'upgrade':
        emit({**base, 'result': 'not_implemented'}, args.format)
        return NOT_IMPLEMENTED
    upkeep = args.operation in ('retention', 'check')
    if args.operation == 'points' or upkeep or create or make or (args.operation == 'restore' and not args.undo):
        cfg = replace(cfg, workstations=[ws for ws in cfg.workstations if ws.repository])
        if not cfg.workstations:
            emit({**base, 'result': 'invalid_config', 'error': 'no workstation has backup.repository'}, args.format)
            return INVALID
    if args.due:
        cfg = replace(cfg, workstations=[ws for ws in cfg.workstations if ws.backup_schedule])
        if not cfg.workstations:
            emit({**base, 'result': 'invalid_config', 'error': 'no workstation has backup.schedule'}, args.format)
            return INVALID
    if args.operation == 'mood':
        from .config import palette
        if args.set not in palette()['moods']:
            emit({**base, 'result': 'invalid_config', 'error': f'--set: not a mood of the palette: {args.set}'}, args.format)
            return INVALID
    if args.operation == 'moonlight':
        actions = [a for a in (args.list, args.pair, args.unpair) if a]
        if len(actions) != 1 or not args.only:
            emit({**base, 'result': 'invalid_config', 'error': 'moonlight: give --only NAME and exactly one of --list, '
                                                              '--pair NAME (PIN on stdin), --unpair NAME'}, args.format)
            return INVALID
        for name in (args.pair, args.unpair):
            if name is not None and not CLIENT_NAME_RE.fullmatch(name):
                emit({**base, 'result': 'invalid_config', 'error': 'client name: 1 to 40 letters, digits, space, . _ -'}, args.format)
                return INVALID
        ws = cfg.workstations[0]
        if not ws.stream.enabled:
            emit({**base, 'result': 'invalid_config', 'error': f'{ws.name}: the stream is not enabled (no Sunshine)'}, args.format)
            return INVALID
        pin = None
        if args.pair is not None:
            pin = sys.stdin.readline().strip()  # not an argument: not visible in ps
            if not re.fullmatch(r'[0-9]{4}', pin):
                emit({**base, 'result': 'invalid_config', 'error': 'the PIN (four digits, shown by Moonlight) goes on stdin'}, args.format)
                return INVALID
    if args.now and (args.operation != 'restarts' or not args.only):
        emit({**base, 'result': 'invalid_config', 'error': '--now goes with restarts --only NAME'}, args.format)
        return INVALID
    if args.operation == 'console':
        if not args.set or not USER_RE.fullmatch(args.set):
            emit({**base, 'result': 'invalid_config', 'error': '--set: name the user who gets the console'}, args.format)
            return INVALID
        targets = [ws for ws in cfg.workstations if args.set in
                   {u.name for u in ws.users if u.console} | set(ws.console_users)]
        if not targets:
            emit({**base, 'result': 'invalid_config', 'error': f'--set: no workstation lets {args.set} hold the console '
                                                            f'(console_users)'}, args.format)
            return INVALID
        cfg = replace(cfg, workstations=targets)
    if args.operation == 'destroy' and not args.yes:
        emit({**base, 'result': 'invalid_config', 'error': 'destroy removes VMs (their data volumes are kept; --delete-volumes removes those too); add --yes'}, args.format)
        return INVALID
    try:
        pve, host, guest = (factories or default_factories)(cfg)
        if args.operation == 'plan':
            plan = ops.plan_for(cfg, pve, host, kiosk_in_scope)
            ops.preview_sessions(cfg, plan, pve, guest)
            data = json.loads(render(plan, 'json'))
            steps = [{**s, 'text': describe(st)} for s, st in zip(data['steps'], plan.steps)]
            emit({**base, 'result': 'planned' if not plan.problems else 'blocked', 'steps': steps,
                  'problems': plan.problems, 'observed': data['observed']}, args.format)
            return OK if not plan.problems else FAILED
        if args.operation == 'apply':
            plan = ops.plan_for(cfg, pve, host, kiosk_in_scope)
            result = ops.apply(cfg, plan, pve, host, guest)
            emit({**base, 'result': 'applied', **result}, args.format)
            return OK
        if args.operation in ('status', 'health'):
            st = ops.status(cfg, pve, host, guest, kiosk_in_scope, state=state_dir(cfg))
            if args.operation == 'status':
                emit({**base, 'result': 'observed', **st}, args.format)
                return OK
            problems = ops.health_problems(cfg, st)
            emit({**base, 'result': 'healthy' if not problems else 'unhealthy', 'problems': problems, **st}, args.format)
            return OK if not problems else FAILED
        if args.operation == 'points' or create:
            out = {}
            for ws in cfg.workstations:
                with backups.open_sessions(cfg, pve, ws, state_dir(cfg)) as session:
                    out[ws.name] = backups.create_repository(ws, session) if create \
                        else {'points': verify.mark(backups.points(ws, session), state_dir(cfg), ws.name)}
            emit({**base, 'result': 'applied' if create else 'listed', 'workstations': out}, args.format)
            return OK
        if upkeep:
            out = {}
            for ws in cfg.workstations:
                out[ws.name] = verify.run(cfg, pve, ws, state_dir(cfg), spec=args.point) if args.restore_test else \
                    retention.check(cfg, pve, ws, state_dir(cfg)) if args.operation == 'check' else \
                    retention.run(cfg, pve, ws, state_dir(cfg), apply=args.yes)
            good = all(o.get('result', 'ok') in ('ok', 'empty') and not o.get('still_damaged') and not o.get('refused')
                       for o in out.values())
            done = 'listed' if args.operation == 'retention' and not args.yes else 'applied'
            emit({**base, 'result': done if good else 'failed', 'workstations': out}, args.format)
            return OK if good else FAILED
        if args.operation == 'restore':
            ws = cfg.workstations[0]
            if args.undo:
                done = restores.undo(pve, ws, guest(ws), state_dir(cfg))
            else:
                def safety() -> dict:
                    if host is None:
                        raise backups.BackupError('backup needs proxmox.host_channel')
                    made = backups.run(cfg, pve, host, ws, guest(ws), state_dir(cfg), tags=('before-restore',))
                    if made['result'] != 'complete':
                        raise backups.BackupError('the point of today is incomplete')
                    return made
                done = restores.run(cfg, pve, ws, guest(ws), state_dir(cfg), what=args.what, spec=args.point, safety=safety,
                                    beside=args.beside, without_safety_point=args.without_safety_point,
                                    reload_only=args.reload_only)
            emit({**base, 'result': 'restored', 'workstation': ws.name, **done}, args.format)
            return OK
        if make:
            if host is None:
                emit({**base, 'result': 'invalid_config', 'error': 'backup needs proxmox.host_channel'}, args.format)
                return INVALID
            if args.due:
                return _due(cfg, pve, host, guest, args, base)
            out, failed = {}, []
            for ws in cfg.workstations:
                try:
                    out[ws.name] = backups.run(cfg, pve, host, ws, guest(ws), state_dir(cfg),
                                               tags=('scheduled',) if args.scheduled else ())
                except (PveError, RemoteError, ConfigError, backups.BackupError, ReaderError, SnapshotError) as exc:
                    failed.append(f'{ws.name}: {exc}')
                else:
                    if out[ws.name]['result'] != 'complete':
                        failed.append(f'{ws.name}: the point is incomplete')
            emit({**base, 'result': 'failed' if failed else 'applied', 'workstations': out,
                  **({'problems': failed, 'error': '; '.join(failed)} if failed else {})}, args.format)
            return FAILED if failed else OK
        if args.operation == 'backup':
            from .guest import stocktake_request
            out, failed = {}, []
            for ws in cfg.workstations:
                st = pve.vm(ws.vmid)
                if st and st.get('status') == 'running':
                    out[ws.name] = guest(ws).stocktake(stocktake_request(ws))
                else:
                    failed.append(f'{ws.name}: the VM is not running')
            emit({**base, 'result': 'dry_run', 'workstations': out, **({'problems': failed} if failed else {})}, args.format)
            return OK if not failed else FAILED
        if args.operation == 'mood':
            import time
            from .guest import mood_document
            doc = mood_document(args.set, revision=int(time.time()))
            changed = {}
            for ws in cfg.workstations:
                st = pve.vm(ws.vmid)
                if st and st.get('status') == 'running':
                    changed[ws.name] = guest(ws).set_mood(doc)
                else:
                    changed[ws.name] = {'skipped': 'VM is not running'}
            emit({**base, 'result': 'applied', 'mood': args.set, 'workstations': changed}, args.format)
            return OK
        if args.operation == 'moonlight':
            ws = cfg.workstations[0]
            st = pve.vm(ws.vmid)
            if not (st and st.get('status') == 'running'):
                emit({**base, 'result': 'failed', 'error': f'{ws.name}: the VM is not running'}, args.format)
                return FAILED
            g = guest(ws)
            if args.list:
                result = {'workstations': {ws.name: g.moonlight_list()}}
            elif args.pair is not None:
                result = {'workstations': {ws.name: g.sunshine_accept(pin, args.pair)}}
            else:
                result = {'workstations': {ws.name: g.sunshine_forget(args.unpair)}}
            emit({**base, 'result': 'applied', **result}, args.format)
            return OK
        if args.operation == 'restarts':
            out = {}
            for ws in cfg.workstations:
                st = pve.vm(ws.vmid)
                if not (st and st.get('status') == 'running'):
                    out[ws.name] = {'skipped': 'VM is not running'}
                else:
                    out[ws.name] = guest(ws).restart_pending() if args.now else guest(ws).health().get('restarts', {})
            failed = [f'{n}: {u} did not come back' for n, o in out.items() for u in o.get('failed', [])]
            emit({**base, 'result': 'failed' if failed else 'applied' if args.now else 'listed', 'workstations': out,
                  **({'problems': failed} if failed else {})}, args.format)
            return FAILED if failed else OK
        if args.operation == 'console':
            changed = {}
            for ws in cfg.workstations:
                st = pve.vm(ws.vmid)
                changed[ws.name] = guest(ws).set_console(args.set, args.force) if st and st.get('status') == 'running' \
                    else {'skipped': 'VM is not running'}
            emit({**base, 'result': 'applied', 'console': args.set, 'workstations': changed}, args.format)
            return OK
        if args.operation == 'bookmarks':
            from .opstend import apps_list
            out: dict = {}
            for ws in cfg.workstations:
                names = sorted({s for a in ws.apps for s in _sources(a)})
                st = pve.vm(ws.vmid)
                if not names:
                    continue
                if not (st and st.get('status') == 'running'):
                    out[ws.name] = {'skipped': 'VM is not running'}
                    continue
                out[ws.name] = {n: guest(ws).set_dynamic(n, apps_list(cfg.bookmark_sources[n])) for n in names}
            emit({**base, 'result': 'applied', 'workstations': out}, args.format)
            return OK
        if args.operation == 'destroy':
            notes: list[str] = []
            gone = ops.destroy(cfg, pve, host, kiosk_in_scope, args.delete_volumes,
                               say=lambda m: (notes.append(m), print(m, file=sys.stderr, flush=True)))
            emit({**base, 'result': 'destroyed', 'destroyed': gone, **({'warnings': notes} if notes else {})}, args.format)
            return OK
    except (PveError, RemoteError, ConfigError, ops.ApplyError, backups.BackupError, ReaderError, SnapshotError,
            restores.RestoreError) as exc:
        emit({**base, 'result': 'failed', 'error': str(exc)}, args.format)
        return FAILED
    emit({**base, 'result': 'not_implemented'}, args.format)
    return NOT_IMPLEMENTED


if __name__ == '__main__':
    sys.exit(main())

"""Command line: ./bin/service OPERATION --config PATH [--format human|json] [--only NAME] [--yes]."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import apply as ops
from .config import ConfigError, load_config
from .plan import describe, render
from .proxmox import ProxmoxClient, PveError
from .ssh import HostHelper, RemoteError, SshRunner

NAME = 'workstation'
OPERATIONS = ('validate', 'plan', 'apply', 'status', 'health', 'mood', 'bookmarks', 'backup', 'restore', 'upgrade', 'destroy')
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
    for name, ws in result.get('workstations', {}).items() if isinstance(result.get('workstations'), dict) else []:
        print(f'  {name}: ' + ', '.join(f'{k}={v}' for k, v in ws.items() if k != 'browser'))
        for b in ws.get('browser', []) or []:
            print(f'    browser {b["user"]}: {b["url"]} (certificate SHA-256 {b.get("fingerprint")})')
    if result.get('kiosk'):
        print(f"  kiosk: {result['kiosk']}")


def _sources(app: dict) -> list[str]:
    from .config import _sources_of
    return _sources_of((app.get('options') or {}).get('bookmarks', []))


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


def main(argv: list[str] | None = None, factories=None) -> int:
    parser = argparse.ArgumentParser(prog='service')
    parser.add_argument('operation', choices=OPERATIONS)
    parser.add_argument('--config', required=True)
    parser.add_argument('--format', choices=('human', 'json'), default='human')
    parser.add_argument('--only', metavar='NAME', help='limit to one workstation')
    parser.add_argument('--yes', action='store_true', help='confirm destroy')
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
    if args.operation in ('backup', 'restore', 'upgrade'):
        emit({**base, 'result': 'not_implemented'}, args.format)
        return NOT_IMPLEMENTED
    if args.operation == 'mood':
        from .config import palette
        if args.set not in palette()['moods']:
            emit({**base, 'result': 'invalid_config', 'error': f'--set: not a mood of the palette: {args.set}'}, args.format)
            return INVALID
    if args.operation == 'destroy' and not args.yes:
        emit({**base, 'result': 'invalid_config', 'error': 'destroy removes VMs and their disks; add --yes'}, args.format)
        return INVALID
    try:
        pve, host, guest = (factories or default_factories)(cfg)
        if args.operation == 'plan':
            plan = ops.plan_for(cfg, pve, host, kiosk_in_scope)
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
            st = ops.status(cfg, pve, host, guest, kiosk_in_scope)
            if args.operation == 'status':
                emit({**base, 'result': 'observed', **st}, args.format)
                return OK
            problems = ops.health_problems(cfg, st)
            emit({**base, 'result': 'healthy' if not problems else 'unhealthy', 'problems': problems, **st}, args.format)
            return OK if not problems else FAILED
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
            gone = ops.destroy(cfg, pve, host, kiosk_in_scope)
            emit({**base, 'result': 'destroyed', 'destroyed': gone}, args.format)
            return OK
    except (PveError, RemoteError, ConfigError, ops.ApplyError) as exc:
        emit({**base, 'result': 'failed', 'error': str(exc)}, args.format)
        return FAILED
    emit({**base, 'result': 'not_implemented'}, args.format)
    return NOT_IMPLEMENTED


if __name__ == '__main__':
    sys.exit(main())

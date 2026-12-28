#!/usr/bin/env python3
"""Services that an upgrade left running old code (the workstation service installs this as a timer).

needrestart is told to leave the desktops, the sign-in gate and Avahi alone (NEEDRESTART below). They are
restarted here, at night: what costs no work as soon as nobody is connected, a desktop only when nothing is open
in it. Upgrades themselves are not held back.

    restarts.py check    what the timer runs: note what waits, restart what may be now, tell the person
    restarts.py now      restart everything that waits, whoever is connected (the operator asked)
"""
from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

GATE, AVAHI, LIGHTDM = 'workstation-gate.service', 'avahi-daemon.service', 'lightdm.service'
KASM_RE = re.compile(r'workstation-kasm@([a-z_][a-z0-9_-]{0,31})\.service')
FREE = (GATE, AVAHI)  # Sunshine ends when Avahi restarts, and comes back; no open work is lost with any of these
NEEDRESTART = r'''# Written by the workstation service: these are restarted when it costs nobody their work
# (/usr/local/lib/workstation/restarts.py).
$nrconf{override_rc}{qr(^workstation-kasm@)} = 0;
$nrconf{override_rc}{qr(^workstation-gate\.service$)} = 0;
$nrconf{override_rc}{qr(^avahi-daemon\.service$)} = 0;
'''
NIGHT = range(2, 6)  # hours of the workstation's own time zone
STATE = Path('/var/lib/workstation/restarts.json')
TOLD = Path('/var/lib/workstation/restarts-told.json')
REBOOT = Path('/run/reboot-required')
SETTINGS = Path('/etc/workstation/restarts.json')
KEEPERS = ('tmux: server', 'screen', 'SCREEN')  # work that goes on without a window


def listed(text: str) -> list[str]:
    """The units needrestart names that are ours to restart."""
    named = [line.split(':', 1)[1].strip() for line in text.splitlines() if line.startswith('NEEDRESTART-SVC:')]
    return [u for u in named if u in (GATE, AVAHI, LIGHTDM) or KASM_RE.fullmatch(u)]


def note(state: dict, units: list[str], now: datetime, security: bool) -> dict:
    return {u: {'since': state.get(u, {}).get('since') or now.isoformat(),
                'security': bool(security or state.get(u, {}).get('security'))} for u in units}


def choose(state: dict, *, now: datetime, busy: dict | None, unused, force_days: int) -> list[str]:
    """What may be restarted now; unused(unit) says that nothing is open in a desktop."""
    if now.hour not in NIGHT or busy is None:
        return []
    nobody = not busy['moonlight'] and not busy['browser']
    out = []
    for unit, entry in state.items():
        kasm = KASM_RE.fullmatch(unit)
        if force_days and now - datetime.fromisoformat(entry['since']) >= timedelta(days=force_days):
            out.append(unit)
        elif unit in FREE:
            if nobody:
                out.append(unit)
        elif kasm:
            if kasm.group(1) not in busy['browser'] and unused(unit):
                out.append(unit)
        elif not busy['moonlight'] and unused(unit):
            out.append(unit)
    return out


def nothing_open(run) -> bool:
    """Whether a desktop shows nothing but itself; run(argv) gives the output of xprop, None when it fails."""
    root = run(['xprop', '-root', '_NET_CLIENT_LIST'])
    if root is None or '#' not in root:
        return False
    for window in re.findall(r'0x[0-9a-f]+', root.split('#', 1)[1]):
        kind = run(['xprop', '-id', window, '_NET_WM_WINDOW_TYPE'])
        if kind is None or not re.search(r'_NET_WM_WINDOW_TYPE_(DESKTOP|DOCK|NOTIFICATION)\b', kind):
            return False
    return True


def seat_people(run) -> list[str] | None:
    """Who is logged in at the screen (seat0); None when that cannot be told. run(argv) is loginctl's output."""
    listed_sessions = run(['loginctl', 'list-sessions', '--no-legend'])
    if listed_sessions is None:
        return None
    people = []
    for line in listed_sessions.splitlines():
        shown = run(['loginctl', 'show-session', line.split()[0], '-p', 'Name', '-p', 'Seat', '-p', 'Class',
                     '-p', 'State'])
        if shown is None:
            return None
        s = dict(item.split('=', 1) for item in shown.splitlines() if '=' in item)
        if s.get('Seat') == 'seat0' and s.get('Class', '').startswith('user') and s.get('State') != 'closing':
            people.append(s['Name'])
    return list(dict.fromkeys(people))


def console_sessions(people: list[str] | None, envs_of, shown: dict) -> tuple[list[tuple[str, dict]], bool]:
    """The console desktops of the people at the screen, and whether every one of them was found."""
    if people is None:
        return [], False
    found, known = [], True
    for name in people:
        own = [(name, e) for e in envs_of(name) if e.get('DISPLAY', '').split('.')[0] not in ('', *shown.values())]
        found += own
        known = known and bool(own)
    return found, known


def connected(ask) -> dict | None:
    """Who is being served a picture (provision.busy); None when that cannot be told."""
    try:
        busy = ask()
        return busy if isinstance(busy['moonlight'], bool) and isinstance(busy['browser'], list) else None
    except Exception:  # whatever went wrong: not knowing is never "nobody"
        return None


def security_upgrade(history: str, since: datetime, policy) -> bool:
    """Whether a package upgraded since then is at a version of a security suite; policy(names) is apt-cache's."""
    names = []
    for block in history.split('\n\n'):
        start = re.search(r'^Start-Date: (\S+)\s+(\S+)', block, re.M)
        line = re.search(r'^Upgrade: (.*)$', block, re.M)
        if start and line and datetime.fromisoformat(f'{start[1]}T{start[2]}') >= since:
            names += re.findall(r'(?:^|\), )([a-z0-9][a-z0-9+.-]*)(?::[a-z0-9]+)? \(', line[1])
    if not names:
        return False
    installed = False
    for line in policy(names).splitlines():
        if re.match(r' (\*\*\*|   ) ?\S+ \d+$', line):
            installed = line.startswith(' ***')
        elif installed and '-security' in line:
            return True
    return False


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def report(state: Path = STATE, reboot: Path = REBOOT) -> dict:
    """For health: what waits for a restart, and whether a new kernel waits for a reboot."""
    waiting = _load(state)
    out = {}
    if waiting:
        out['services'] = [{'unit': u, **e} for u, e in waiting.items()]
    if reboot.exists():
        out['reboot'] = True
    return out


# --- in the workstation, as root ---------------------------------------------------------------------

def _out(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=300, check=False).stdout


def _displays(folder: Path = Path('/etc/workstation/kasm')) -> dict[str, str]:
    """{user: the display of their browser desktop}."""
    found = {env.stem: re.search(r'WS_DISPLAY=([0-9]+)', env.read_text()) for env in folder.glob('*.env')}
    return {name: f':{m.group(1)}' for name, m in found.items() if m}


def _loginctl(argv: list[str]) -> str | None:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    return done.stdout if done.returncode == 0 else None


def _sessions(unit: str) -> tuple[list[tuple[str, dict]], bool]:
    """([(user, environment)] of the desktops a unit holds, whether that could be told)."""
    import provision
    kasm, shown = KASM_RE.fullmatch(unit), _displays()
    if not kasm:
        return console_sessions(seat_people(_loginctl), provision.session_envs, shown)
    name = kasm.group(1)
    found = [(name, e) for e in provision.session_envs(name) if e.get('DISPLAY', '').split('.')[0] == shown.get(name)]
    return found, bool(found)


def _unused(unit: str) -> bool:
    found, known = _sessions(unit)
    if not known:
        return False
    for name, env in found:
        uid = pwd.getpwnam(name).pw_uid
        for proc in Path('/proc').glob('[0-9]*'):
            try:
                if proc.stat().st_uid == uid and (proc / 'comm').read_text().strip() in KEEPERS:
                    return False
            except OSError:
                continue

        def run(argv, name=name, env=env):
            done = subprocess.run(['runuser', '-u', name, '--', 'env', *[f'{k}={v}' for k, v in env.items()], *argv],
                                  capture_output=True, text=True, timeout=30, check=False)
            return done.stdout if done.returncode == 0 else None
        if not nothing_open(run):
            return False
    return True


def _tell(state: dict, now: datetime) -> None:
    """A note on the desktop of a person whose desktop waits, once a day."""
    told = _load(TOLD)
    for unit, entry in state.items():
        if unit in FREE or now - datetime.fromisoformat(told.get(unit, '2000-01-01T00:00:00+00:00')) < timedelta(days=1):
            continue
        what = 'A security update' if entry['security'] else 'An update'
        text = (f'{what} waits for this desktop to restart (since {entry["since"][:10]}). It happens at night once no '
                f'program is open here; close your programs when you leave.')
        for name, env in _sessions(unit)[0]:
            done = subprocess.run(['runuser', '-u', name, '--', 'env', *[f'{k}={v}' for k, v in env.items()],
                                   'notify-send', '-u', 'critical' if entry['security'] else 'normal',
                                   'Restart pending', text], capture_output=True, timeout=30, check=False)
            if done.returncode == 0:
                told[unit] = now.isoformat()
    TOLD.write_text(json.dumps(told))


def look(state: dict, now: datetime) -> dict:
    units = listed(_out(['needrestart', '-b', '-r', 'l']))
    history = Path('/var/log/apt/history.log')
    fresh = [u for u in units if u not in state]
    secure = bool(fresh) and security_upgrade(history.read_text(errors='replace') if history.exists() else '',
                                              (now - timedelta(days=2)).replace(tzinfo=None),
                                              lambda names: _out(['apt-cache', 'policy', *names]))
    return note(state, units, now, secure)


def main(argv: list[str]) -> int:
    if argv not in (['check'], ['now']):
        print('usage: restarts.py check|now', file=sys.stderr)
        return 2
    import provision
    now = datetime.now().astimezone()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    state = look(_load(STATE), now)
    chosen = list(state) if argv == ['now'] else choose(
        state, now=now, busy=connected(lambda: provision.busy(strict=True)), unused=_unused, force_days=int(_load(SETTINGS).get('force_days', 0)))
    failed = [u for u in chosen if subprocess.run(['systemctl', 'try-restart', u], check=False).returncode != 0]
    state = {u: e for u, e in state.items() if u not in chosen or u in failed}
    STATE.write_text(json.dumps(state))
    if argv == ['check']:
        _tell(state, now)
    print(json.dumps({'restarted': [u for u in chosen if u not in failed], 'failed': failed, 'waiting': sorted(state)}))
    return 1 if failed else 0


if __name__ == '__main__':
    os.environ.setdefault('PATH', '/usr/sbin:/usr/bin:/sbin:/bin')
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Put app launchers into the bottom dock of the Xfce panel of the user running this (idempotent).

    dock.py add FILE.desktop...    FILE is a desktop file id from /usr/share/applications or the Flatpak exports
    dock.py sync FILE.desktop...   make the launchers of the dock exactly these, in this order (no duplicates)
    dock.py heal FILE.desktop...   sync only when a launcher of the dock lost its desktop file

Run as the user. With a running session the change reaches the live panel (the session's bus is used);
without one a private bus writes the user's panel settings for the next login.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DESKTOP_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.desktop$')
DIRS = ('/usr/share/applications', '/var/lib/flatpak/exports/share/applications', '/usr/local/share/applications')
CHANNEL = 'xfce4-panel'

PRIVATE_BUS = 'WS_DOCK_PRIVATE_BUS'


def session_pids() -> list[str]:
    return subprocess.run(['pgrep', '-u', str(os.getuid()), 'xfce4-session'], capture_output=True, text=True).stdout.split()


def environ_of(pid: str) -> dict[str, str]:
    try:
        raw = Path(f'/proc/{pid}/environ').read_bytes().decode(errors='replace')
    except OSError:
        return {}
    return dict(item.split('=', 1) for item in raw.split('\0') if '=' in item)


def session_bus() -> str | None:
    """The bus of the session to work on. Each session has its own panel settings daemon: a caller inside
    a session means that one; from outside the console (:0) comes first."""
    if os.environ.get('DISPLAY') and os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
        return os.environ['DBUS_SESSION_BUS_ADDRESS']
    found = [environ_of(pid) for pid in session_pids()]
    for env in sorted(found, key=lambda e: e.get('DISPLAY', '').split('.')[0] != ':0'):
        if env.get('DBUS_SESSION_BUS_ADDRESS'):
            return env['DBUS_SESSION_BUS_ADDRESS']
    return None


def xq(*args: str, env: dict) -> str:
    return subprocess.run(['xfconf-query', '-c', CHANNEL, *args], capture_output=True, text=True, env=env, check=True).stdout


def ints(text: str) -> list[int]:
    return [int(x) for x in text.splitlines() if x.strip().isdigit()]  # skips the 'array with N items' header


def find_desktop(name: str) -> Path | None:
    return next((Path(d) / name for d in DIRS if (Path(d) / name).is_file()), None)


def add(files: list[str], env: dict) -> list[str]:
    props = xq('-lv', env=env).splitlines()
    types = {m.group(1): m.group(2) for line in props if (m := re.match(r'^/plugins/plugin-(\d+)\s+(\S+)$', line))}
    panels = {m.group(1): ints(xq('-p', f'/panels/panel-{m.group(1)}/plugin-ids', env=env))
              for line in props if (m := re.match(r'^/panels/panel-(\d+)/plugin-ids\s', line))}
    launchers = lambda ids: [i for i in ids if types.get(str(i)) == 'launcher']  # noqa: E731
    dock = max(panels, key=lambda k: len(launchers(panels[k])), default=None)
    if dock is None or not launchers(panels[dock]):
        raise RuntimeError('no dock panel with launchers found')
    ids = panels[dock]
    have = set()
    for i in launchers(ids):
        have |= set(xq('-p', f'/plugins/plugin-{i}/items', env=env).split()) & set(files)
    new_id = max([int(k) for k in types] + [0]) + 1
    added = []
    at = max(ids.index(i) for i in launchers(ids)) + 1
    for name in files:
        if name in have:
            continue
        src = find_desktop(name)
        if src is None:
            continue  # the app is not installed (yet)
        target = Path.home() / '.config/xfce4/panel' / f'launcher-{new_id}'
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target / name)
        xq('--create', '-p', f'/plugins/plugin-{new_id}', '-t', 'string', '-s', 'launcher', env=env)
        xq('--create', '-p', f'/plugins/plugin-{new_id}/items', '-t', 'string', '-s', name, '--force-array', env=env)
        ids.insert(at, new_id)
        at += 1
        new_id += 1
        added.append(name)
    if added:
        args = ['-p', f'/panels/panel-{dock}/plugin-ids']
        for i in ids:
            args += ['-t', 'int', '-s', str(i)]
        xq(*args, env=env)
    return added


def sync(files: list[str], env: dict) -> list[str]:
    """Replace the launchers of the dock by exactly these (the panel's own defaults included: no browser twice)."""
    props = xq('-lv', env=env).splitlines()
    types = {m.group(1): m.group(2) for line in props if (m := re.match(r'^/plugins/plugin-(\d+)\s+(\S+)$', line))}
    panels = {m.group(1): ints(xq('-p', f'/panels/panel-{m.group(1)}/plugin-ids', env=env))
              for line in props if (m := re.match(r'^/panels/panel-(\d+)/plugin-ids\s', line))}
    launchers = lambda ids: [i for i in ids if types.get(str(i)) == 'launcher']  # noqa: E731
    dock = max(panels, key=lambda k: len(launchers(panels[k])), default=None)
    if dock is None:
        raise RuntimeError('no dock panel found')
    ids = panels[dock]
    at = min((ids.index(i) for i in launchers(ids)), default=len(ids))
    keep = [i for i in ids if i not in launchers(ids)]
    alone = len(session_pids()) <= 1  # the folders are shared: another session's panel may still show them
    for i in launchers(ids):   # forget the old launchers (and their copies of the desktop files)
        subprocess.run(['xfconf-query', '-c', CHANNEL, '-r', '-R', '-p', f'/plugins/plugin-{i}'], env=env, capture_output=True)
        if alone:
            shutil.rmtree(Path.home() / '.config/xfce4/panel' / f'launcher-{i}', ignore_errors=True)
    new_id = max([int(k) for k in types] + [0]) + 1
    placed, added = [], []
    for name in files:
        src = find_desktop(name)
        if src is None:
            continue
        target = Path.home() / '.config/xfce4/panel' / f'launcher-{new_id}'
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target / name)
        xq('--create', '-p', f'/plugins/plugin-{new_id}', '-t', 'string', '-s', 'launcher', env=env)
        xq('--create', '-p', f'/plugins/plugin-{new_id}/items', '-t', 'string', '-s', name, '--force-array', env=env)
        placed.append(new_id)
        added.append(name)
        new_id += 1
    ids = keep[:at] + placed + keep[at:]
    args = ['-p', f'/panels/panel-{dock}/plugin-ids']
    for i in ids:
        args += ['-t', 'int', '-s', str(i)]
    xq(*args, env=env)
    return added


def heal(files: list[str], env: dict) -> list[str]:
    """sync, but only when a launcher lost its desktop file or has none (it then shows a stand-in icon)."""
    for line in xq('-lv', env=env).splitlines():
        m = re.match(r'^/plugins/plugin-(\d+)\s+launcher$', line)
        if not m:
            continue
        folder = Path.home() / '.config/xfce4/panel' / f'launcher-{m.group(1)}'
        items = xq('-p', f'/plugins/plugin-{m.group(1)}/items', env=env).splitlines()
        names = [item for item in items if DESKTOP_RE.fullmatch(item)]
        # the panel empties the items of a launcher whose file disappeared
        if not names or not all((folder / name).is_file() for name in names):
            return sync(files, env)
    return []


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == 'sync':
        verb = sync
    elif len(argv) >= 2 and argv[1] == 'add':
        verb = add
    elif len(argv) >= 2 and argv[1] == 'heal':
        verb = heal
    else:
        print(__doc__)
        return 2
    if len(argv) < 3 or not all(DESKTOP_RE.fullmatch(a) for a in argv[2:]):
        print(__doc__)
        return 2
    env = dict(os.environ)
    bus = session_bus()
    if not bus and env.get(PRIVATE_BUS):  # started again inside our own private bus: use it
        bus = env.get('DBUS_SESSION_BUS_ADDRESS')
        if not bus:
            print('dock: no session bus inside dbus-run-session', file=sys.stderr)
            return 1
    if bus:
        env['DBUS_SESSION_BUS_ADDRESS'] = bus
        added = verb(argv[2:], env)
        if added or argv[1] == 'sync':  # the panel picks up new launchers only after a restart
            subprocess.run(['xfce4-panel', '-r'], env=env, capture_output=True)
    else:  # no session: a private bus; xfconfd writes the user's files on exit
        env[PRIVATE_BUS] = '1'  # the second run must not start yet another bus (that loop was a fork bomb)
        code = subprocess.run(['dbus-run-session', '--', sys.executable, __file__, *argv[1:]], env=env).returncode
        return code
    print(' '.join(added))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

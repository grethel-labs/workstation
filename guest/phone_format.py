#!/usr/bin/env python3
"""The phone format of one Xfce session (run as the session's user, with its DISPLAY and session bus).

    phone_format.py set W H [--mirror :N]   W H are the phone's screen in CSS pixels
    phone_format.py tidy W H [--mirror :N]  keep it: maximize new windows, set again after a restart
    phone_format.py restore                 back to what was there before (nothing to do is fine)

The screen takes the phone's shape at twice its CSS size and Xfce scales by two, so everything is shown
twice as large. What gets changed is saved first, per display, and put back exactly by `restore`.
`tidy` exits with 3 when somebody else restored (a Moonlight stream started): do not set it again.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dock  # noqa: E402

SCALE = 2
# what a phone reports; anything outside is no phone and is ignored
CSS_RANGE = (200, 2000)
CSS_WIDTH, CSS_HEIGHT = (320, 1100), (300, 1400)  # what the desktop can still be used at
# KasmVNC logs the path without its query, so the message is the path; 404 is the normal answer
REQUEST_RE = re.compile(r'"GET /ws-format/(?:([0-9]{1,4})x([0-9]{1,4})|(desktop))(?:-[0-9]{1,16})? HTTP/1\.[01]" (?:200|404)')
XSETTINGS = {'/Gdk/WindowScalingFactor': ('int', str(SCALE)), '/Gtk/CursorThemeSize': ('int', str(24 * SCALE))}
TOP_KEEP = ('applicationsmenu', 'whiskermenu', 'windowmenu', 'systray', 'statusnotifier', 'pulseaudio',
            'notification-plugin', 'power-manager-plugin', 'clock', 'actions')
MAXIMIZED = 'maximized_vert,maximized_horz'
RESTORED_ELSEWHERE = 3


def format_size(css_w: int, css_h: int) -> tuple[int, int] | None:
    """The screen size for a phone of css_w x css_h; None for measures no phone has."""
    if not all(CSS_RANGE[0] <= v <= CSS_RANGE[1] for v in (css_w, css_h)):
        return None
    width = min(max(css_w, CSS_WIDTH[0]), CSS_WIDTH[1]) * SCALE
    height = min(max(css_h, CSS_HEIGHT[0]), CSS_HEIGHT[1]) * SCALE
    return width // 8 * 8, height  # video timings want a width divisible by 8


def parse_request(line: str) -> str | tuple[int, int] | None:
    """A KasmVNC log line -> 'desktop', the phone's measures, or None."""
    m = REQUEST_RE.search(line)
    if not m:
        return None
    if m.group(3):
        return 'desktop'
    css = int(m.group(1)), int(m.group(2))
    return css if format_size(*css) else None


def dock_size(css_w: int, launchers: int, current: int) -> int:
    """A panel row size at which all launchers of the dock fit into the phone's width."""
    return max(20, min(current, (css_w - 12) // max(launchers, 1) - 3))


def top_ids(ids: list[int], types: dict[int, str], expanding: set[int], menu: int) -> list[int]:
    """The plugins of the top panel on a phone: no task list and pager, but a window menu (id `menu`)."""
    keep = [i for i in ids if types.get(i) in TOP_KEEP or i in expanding]
    if menu not in keep:
        first = next((n + 1 for n, i in enumerate(keep) if types.get(i) in ('applicationsmenu', 'whiskermenu')), 0)
        keep.insert(first, menu)
    return keep


def out(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=15).stdout


def xfconf_get(channel: str, prop: str) -> str | None:
    done = subprocess.run(['xfconf-query', '-c', channel, '-p', prop], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def xfconf_put(channel: str, prop: str, kind: str, value: str | None) -> None:
    if value is None:
        out(['xfconf-query', '-c', channel, '-p', prop, '-r', '-R'])
    else:
        out(['xfconf-query', '-c', channel, '-p', prop, '--create', '-t', kind, '-s', value])


def put_ids(prop: str, ids: list[int]) -> None:
    args = ['xfconf-query', '-c', 'xfce4-panel', '-p', prop, '--force-array']
    for i in ids:
        args += ['-t', 'int', '-s', str(i)]
    out(args)


def screen(display: str) -> tuple[str, str] | None:
    """(output name, 'WxH') of a display."""
    text = out(['xrandr', '-d', display])
    name = re.search(r'^(\S+) connected', text, re.M)
    size = re.search(r'current (\d+) x (\d+)', text)
    return (name.group(1), f'{size.group(1)}x{size.group(2)}') if name and size else None


def set_screen(display: str, size: str) -> None:
    now = screen(display)
    if now is None or now[1] == size:
        return
    output, mode = now[0], size
    if not re.search(rf'^\s+{size}\s', out(['xrandr', '-d', display]), re.M):
        mode = f'ws-{size}'
        timing = re.search(r'^Modeline "[^"]*"\s+(.*)$', out(['cvt', *size.split('x'), '60']), re.M)
        if timing:
            out(['xrandr', '-d', display, '--newmode', mode, *timing.group(1).split()])
            out(['xrandr', '-d', display, '--addmode', output, mode])
    out(['xrandr', '-d', display, '--output', output, '--mode', mode])


def follow_mirror(mirror: str | None, size: str) -> None:
    """The browser's copy of the console gets the same size; kasmxproxy (restarted by its loop) then copies all of it."""
    if not mirror or (now := screen(mirror)) is None or now[1] == size:
        return
    set_screen(mirror, size)
    out(['pkill', '-u', str(os.getuid()), '-f', f'^kasmxproxy -a :0 -v {mirror}( |$)'])


def windows() -> list[str]:
    """Normal program windows (panels and the desktop sit on no workspace: -1)."""
    found = []
    for line in out(['wmctrl', '-l']).splitlines():
        cols = line.split()
        if len(cols) >= 2 and cols[1] != '-1' and '_NET_WM_WINDOW_TYPE_DIALOG' not in out(
                ['xprop', '-id', cols[0], '_NET_WM_WINDOW_TYPE']):
            found.append(cols[0])
    return found


def maximize(state: dict) -> None:
    """Every window fills the phone; those not maximized before are remembered."""
    for window in windows():
        if window in state['windows'] or window in state['seen']:
            continue
        if '_NET_WM_STATE_MAXIMIZED_VERT' not in out(['xprop', '-id', window, '_NET_WM_STATE']):
            out(['wmctrl', '-i', '-r', window, '-b', f'add,{MAXIMIZED}'])
            state['windows'].append(window)
        state['seen'].append(window)


def panels() -> tuple[dict[int, str], dict[int, list[int]]]:
    """(plugin id -> type, panel number -> plugin ids)."""
    listed = dock.xq('-lv', env=dict(os.environ)).splitlines()
    types = {int(m.group(1)): m.group(2) for line in listed if (m := re.match(r'^/plugins/plugin-(\d+)\s+(\S+)$', line))}
    found = {int(m.group(1)): dock.ints(dock.xq('-p', f'/panels/panel-{m.group(1)}/plugin-ids', env=dict(os.environ)))
             for line in listed if (m := re.match(r'^/panels/panel-(\d+)/plugin-ids\s', line))}
    return types, found


def panel_running() -> bool:
    return 'true' in out(['gdbus', 'call', '--session', '-d', 'org.freedesktop.DBus', '-o', '/org/freedesktop/DBus',
                          '-m', 'org.freedesktop.DBus.NameHasOwner', 'org.xfce.Panel'])


SETTLE_SECONDS = 10


def session_ready() -> bool:
    """A session just starting still sets its screen size and builds its panels: what is read then is not
    what the person has."""
    return bool(out(['pgrep', '-u', str(os.getuid()), '--older', str(SETTLE_SECONDS), '-x', 'xfce4-session'])) and panel_running()


def restart_panel() -> None:
    """The panel redraws its icons only after a restart. Asked while it is still starting, it shows an error
    dialog: wait until it is on the bus."""
    for _ in range(20):
        if panel_running():
            # not waited for: the command can block for as long as the panel takes (or shows a dialog)
            subprocess.Popen(['xfce4-panel', '-r'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        time.sleep(0.5)


def plan_panels() -> dict | None:
    """What the panels look like now, and which is the top one (with the task list) and the dock."""
    types, found = panels()
    if not found:
        return None
    top = next((n for n, ids in found.items() if any(types.get(i) == 'tasklist' for i in ids)), None)
    count = {n: sum(types.get(i) == 'launcher' for i in ids) for n, ids in found.items() if n != top}
    bottom = max(count, key=count.get, default=None)
    plan: dict = {'top': None, 'dock': None}
    if top is not None:
        menu = next((i for i in found[top] if types.get(i) == 'windowmenu'), None)
        added = menu is None
        menu = max(types, default=0) + 1 if added else menu
        expanding = {i for i in found[top] if types.get(i) == 'separator'
                     and xfconf_get('xfce4-panel', f'/plugins/plugin-{i}/expand') == 'true'}
        plan['top'] = {'panel': top, 'ids': found[top], 'menu': menu, 'added': added,
                       'phone': top_ids(found[top], types, expanding, menu)}
    if bottom is not None and count[bottom]:
        plan['dock'] = {'panel': bottom, 'size': xfconf_get('xfce4-panel', f'/panels/panel-{bottom}/size'),
                        'autohide': xfconf_get('xfce4-panel', f'/panels/panel-{bottom}/autohide-behavior'),
                        'launchers': count[bottom] + 2}  # show-desktop and the folder menu take a place too
    return plan


def state_file(display: str) -> Path:
    number = re.sub(r'\D', '', display.split('.')[0])
    return Path.home() / '.local/share/workstation' / f'phone-format-{number}.json'


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


@contextlib.contextmanager
def locked():
    """One change at a time: a stream's restore must not run into the watcher's next look."""
    path = Path.home() / '.cache' / 'ws-phone-format.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def apply(css: tuple[int, int], mirror: str | None) -> int:
    size = format_size(*css)
    display = os.environ.get('DISPLAY', '').split('.')[0]
    now = screen(display)
    if size is None or now is None:
        return 1
    path = state_file(display)
    state = load(path)
    if not (session_ready() if state is None else panel_running()):
        return 1  # a session still starting: asked again at the next look
    if state is None:  # save first: whatever happens next, restore knows the way back
        plan = plan_panels()
        if plan is None:
            return 1
        state = {'size': now[1], 'mirror': mirror, 'windows': [], 'seen': [], 'panel': plan,
                 'xsettings': {p: xfconf_get('xsettings', p) for p in XSETTINGS},
                 'wm_theme': xfconf_get('xfwm4', '/general/theme')}
    state['mirror'], state['css'], state['seen'] = mirror, list(css), []
    save(path, state)
    maximize(state)  # before the screen shrinks: the window manager then keeps the old place for later
    wanted = f'{size[0]}x{size[1]}'
    set_screen(display, wanted)
    follow_mirror(mirror, wanted)
    for prop, (kind, value) in XSETTINGS.items():
        xfconf_put('xsettings', prop, kind, value)
    if state['wm_theme'] == 'Default':
        xfconf_put('xfwm4', '/general/theme', 'string', 'Default-xhdpi')
    top, bottom = state['panel']['top'], state['panel']['dock']
    if top:
        if top['added']:
            xfconf_put('xfce4-panel', f'/plugins/plugin-{top["menu"]}', 'string', 'windowmenu')
        put_ids(f'/panels/panel-{top["panel"]}/plugin-ids', top['phone'])
    if bottom:
        current = int(bottom['size'] or 48)
        xfconf_put('xfce4-panel', f'/panels/panel-{bottom["panel"]}/size', 'uint',
                   str(dock_size(size[0] // SCALE, bottom['launchers'], current)))
        # a hidden dock cannot be hovered back with a finger, and full-screen windows would cover it
        xfconf_put('xfce4-panel', f'/panels/panel-{bottom["panel"]}/autohide-behavior', 'uint', '0')
    restart_panel()
    save(path, state)
    return 0


def restore() -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    path = state_file(display)
    state = load(path)
    if state is None:
        return 0
    for prop, (kind, _) in XSETTINGS.items():
        xfconf_put('xsettings', prop, kind, state['xsettings'][prop])
    if state['wm_theme'] == 'Default':
        xfconf_put('xfwm4', '/general/theme', 'string', 'Default')
    top, bottom = state['panel']['top'], state['panel']['dock']
    if top:
        put_ids(f'/panels/panel-{top["panel"]}/plugin-ids', top['ids'])
        if top['added']:
            xfconf_put('xfce4-panel', f'/plugins/plugin-{top["menu"]}', 'string', None)
    if bottom:
        xfconf_put('xfce4-panel', f'/panels/panel-{bottom["panel"]}/size', 'uint', bottom['size'])
        xfconf_put('xfce4-panel', f'/panels/panel-{bottom["panel"]}/autohide-behavior', 'uint', bottom['autohide'])
    set_screen(display, state['size'])
    follow_mirror(state['mirror'], state['size'])
    for window in state['windows']:
        out(['wmctrl', '-i', '-r', window, '-b', f'remove,{MAXIMIZED}'])
    restart_panel()
    path.unlink(missing_ok=True)
    return 0


def tidy(css: tuple[int, int], mirror: str | None) -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    path = state_file(display)
    state = load(path)
    if state is None:
        return RESTORED_ELSEWHERE
    size, now = format_size(*css), screen(display)
    if size is None or now is None:
        return 1
    if now[1] != f'{size[0]}x{size[1]}':  # the session or the console started again
        return apply(css, mirror)
    follow_mirror(mirror, now[1])
    maximize(state)
    save(path, state)
    return 0


def main(argv: list[str]) -> int:
    args = argv[1:]
    if args[:1] == ['restore']:
        try:
            with locked():
                return restore()
        except (OSError, RuntimeError, subprocess.SubprocessError, KeyError, ValueError) as exc:
            print(f'phone format: {exc}', file=sys.stderr)
            return 0  # Sunshine runs this before a stream; a failure here must not stop the stream
    if len(args) in (3, 5) and args[0] in ('set', 'tidy') and args[1].isdigit() and args[2].isdigit():
        mirror = args[4] if len(args) == 5 and args[3] == '--mirror' and re.fullmatch(r':\d{1,3}', args[4]) else None
        with locked():
            return (apply if args[0] == 'set' else tidy)((int(args[1]), int(args[2])), mirror)
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""The phone format of one Xfce session (run as the session's user, with its DISPLAY and session bus).

    phone_format.py set W H [--mirror :N]   W H are the phone's screen in CSS pixels
    phone_format.py tidy W H [--mirror :N]  keep it: maximize new windows, set again after a restart
    phone_format.py restore                 back to what was there before (nothing to do is fine)
    phone_format.py close                   close the program window in front (the phone's "Close" key)
    phone_format.py home                    show the start page (the phone's "Home" key); pressed there: back to the programs
    phone_format.py cards                   show the open windows as cards (the phone's "Windows" key)

The screen takes the phone's shape at twice its CSS size and Xfce scales by two, so everything is shown
twice as large. The start page (phone_home.py) replaces the dock, programs are maximized without a title
bar. What gets changed is saved first, per display, and put back exactly by `restore`.
Windows go back to the place and size they had; those opened on the phone get two thirds of the work area.
`tidy` exits with 3 when somebody else restored (a Moonlight stream started): do not set it again.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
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
MAX_WIDTH, MAX_HEIGHT = 1400, 1400  # logical pixels of the largest desktop
# The least the desktop offers, in logical pixels (device pixels / SCALE). Measured minimum widths: Chrome 520,
# Prism Launcher 512, VS Code 400 x 270. PANELS is what the top panel and the dock take of the height.
MIN_WIDTH, PANELS = 540, 80
MIN_HEIGHT = 300 + PANELS
# KasmVNC logs the path without its query, so the message is the path; 404 is the normal answer
REQUEST_RE = re.compile(r'"GET /ws-format/(?:([0-9]{1,4})x([0-9]{1,4})|(desktop))(?:-[0-9]{1,16})? HTTP/1\.[01]" (?:200|404)')
CURSOR, CURSOR_SIZE = '/Gtk/CursorThemeSize', 24
XSETTINGS = {'/Gdk/WindowScalingFactor': ('int', str(SCALE)), CURSOR: ('int', str(CURSOR_SIZE * SCALE))}
TOP_KEEP = ('applicationsmenu', 'whiskermenu', 'windowmenu', 'systray', 'statusnotifier', 'pulseaudio',
            'notification-plugin', 'power-manager-plugin', 'clock', 'actions')
MAXIMIZED = 'maximized_vert,maximized_horz'
RESTORED_ELSEWHERE = 3
# The phone's "Close" key, bound only while the desktop has the phone's shape. Alt+F4 would also close the
# desktop itself (Xfce then asks to log out).
CLOSE_KEY = '/commands/custom/<Primary><Alt>w'
CARDS_TITLE = 'ws-phone-cards'  # the start page's own window of cards: never treated as a program's
CARDS_KEY = '/commands/custom/<Primary><Alt>s'
# Not Xfce's "show desktop" itself (Ctrl+Alt+D): that only toggles, and a program opened from the start page
# leaves it switched on, so the next "Home" would not lead there.
HOME_KEY = '/commands/custom/<Primary><Alt>h'
# restored as they were: programs fill the picture, the top panel hides under them and shows on the start page
PHONE_ONLY = {('xfwm4', '/general/titleless_maximize'): ('bool', 'true')}
TOP_PHONE = {'autohide-behavior': '1', 'size': '40'}
CASCADE = 32  # pixels between windows placed one over the other
PANEL_SECONDS = 3.0  # a restarted panel is up again
PANELS_PENDING_SECONDS = 30  # sizes not said again by then are not: they may be changed on purpose since
RESIZE_SECONDS = 1.0  # programs take the normal scaling a moment after it is set; then they are placed


def format_size(css_w: int, css_h: int, need: tuple[int, int] | list[int] = (0, 0)) -> tuple[int, int] | None:
    """The screen size for a phone of css_w x css_h: its shape, large enough that programs fit (MIN_WIDTH x
    MIN_HEIGHT, or `need` logical pixels) up to the largest desktop; None for measures no phone has."""
    if not all(CSS_RANGE[0] <= v <= CSS_RANGE[1] for v in (css_w, css_h)):
        return None
    width, height = min(css_w, MAX_WIDTH), min(css_h, MAX_HEIGHT)
    factor = max(1, max(MIN_WIDTH, need[0]) / width, max(MIN_HEIGHT, need[1]) / height)
    factor = max(1, min(factor, MAX_WIDTH / width, MAX_HEIGHT / height))
    # video timings want a width divisible by 8; the small subtraction keeps exact results from rounding up
    return (math.ceil(width * factor * SCALE / 8 - 1e-9) * 8,
            math.ceil(height * factor - 1e-9) * SCALE)


def parse_request(line: str) -> str | tuple[int, int] | None:
    """A KasmVNC log line -> 'desktop', the phone's measures, or None."""
    m = REQUEST_RE.search(line)
    if not m:
        return None
    if m.group(3):
        return 'desktop'
    css = int(m.group(1)), int(m.group(2))
    return css if format_size(*css) else None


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


def windows(dialog: bool = False) -> list[str]:
    """Normal program windows, or the dialogs (panels and the desktop sit on no workspace: -1)."""
    found = []
    for line in out(['wmctrl', '-l']).splitlines():
        cols = line.split()
        if len(cols) >= 2 and cols[1] != '-1' and not line.endswith(CARDS_TITLE) and ('_NET_WM_WINDOW_TYPE_DIALOG' in out(
                ['xprop', '-id', cols[0], '_NET_WM_WINDOW_TYPE'])) == dialog:
            found.append(cols[0])
    return found


def places() -> dict[str, list[int]]:
    """window -> [x, y, width, height]"""
    rows = (line.split() for line in out(['wmctrl', '-lG']).splitlines())
    return {c[0]: [int(v) for v in c[2:6]] for c in rows if len(c) >= 6}


def move(window: str, x: int, y: int, width: int = -1, height: int = -1) -> None:
    """wmctrl places the frame but reports the inside: asked a second time, corrected by the difference."""
    out(['wmctrl', '-i', '-r', window, '-e', f'0,{x},{y},{width},{height}'])
    now = places().get(window)
    if now and now[:2] != [x, y]:
        out(['wmctrl', '-i', '-r', window, '-e', f'0,{2 * x - now[0]},{2 * y - now[1]},{width},{height}'])


def maximized(window: str) -> bool:
    return '_NET_WM_STATE_MAXIMIZED_VERT' in out(['xprop', '-id', window, '_NET_WM_STATE'])


def work_area(width: int, height: int) -> list[int]:
    """[x, y, width, height] of the screen without the panels."""
    found = re.search(r'= (\d+), (\d+), (\d+), (\d+)', out(['xprop', '-root', '_NET_WORKAREA']))
    return [int(v) for v in found.groups()] if found else [0, 0, width, height]


def places_back(before: dict, ours: list[str], now: dict, size: tuple[int, int], area: list[int]):
    """Where the windows that are not maximized go on the computer's screen of `size`: (window, exact,
    [x, y, width, height]). `before` holds the windows that were there before the phone (None: maximized),
    `ours` those the phone maximized."""
    width, height = size
    ax, ay, aw, ah = area
    w, h = aw * 2 // 3, ah * 2 // 3
    placed = 0
    for window, (x, y, wide, high) in now.items():
        old = before.get(window)
        if old and old[2] <= width and old[3] <= height:
            yield window, True, old
        elif window in ours or x < 0 or y < 0 or x + wide > width or y + high > height:
            step = CASCADE * (placed % 6)
            placed += 1
            yield window, False, [ax + (aw - w) // 2 + step, ay + (ah - h) // 2 + step, w, h]


def place_windows(state: dict, size: str) -> None:
    if not windows():
        return
    time.sleep(RESIZE_SECONDS)
    width, height = (int(v) for v in size.split('x'))
    found = places()
    now = {window: found[window] for window in windows() if window in found and not maximized(window)}
    for window, exact, (x, y, w, h) in places_back(state.get('before', {}), state['windows'], now, (width, height),
                                                   work_area(width, height)):
        if exact:
            move(window, x, y, w, h)
        else:  # the frame's corner: the title bar is inside the work area
            out(['wmctrl', '-i', '-r', window, '-e', f'0,{x},{y},{w},{h}'])


def fit_dialogs(width: int, height: int) -> None:
    """Dialogs are not maximized: one that sticks out of the smaller screen is moved in."""
    found = places()
    for window in windows(dialog=True):
        if window in found:
            x, y, w, h = found[window]
            inside = max(0, min(x, width - w)), max(0, min(y, height - h))
            if inside != (x, y):
                move(window, *inside)


def window_need() -> list[int]:
    """Logical [width, height] of the desktop at which the minimum sizes of all open windows fit."""
    need = [0, 0]
    for window in windows():
        hint = re.search(r'minimum size: (\d+) by (\d+)', out(['xprop', '-id', window, 'WM_NORMAL_HINTS']))
        if hint:
            need = [max(need[0], math.ceil(int(hint.group(1)) / SCALE)),
                    max(need[1], math.ceil(int(hint.group(2)) / SCALE) + PANELS)]
    return need


def maximize(state: dict, path: Path) -> None:
    """Every window fills the phone; those not maximized before are remembered. A window is asked until it
    is maximized once (the window manager refuses while the screen is too small), then left to the person."""
    for window in windows():
        if window in state['seen']:
            continue
        if maximized(window):
            state['seen'].append(window)
            continue
        if window not in state['windows']:
            state['windows'].append(window)
            save(path, state)  # before: should this die now, restore still knows the window
        out(['wmctrl', '-i', '-r', window, '-b', f'add,{MAXIMIZED}'])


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
    plan: dict = {'top': None, 'dock': None}
    count = {n: sum(types.get(i) == 'launcher' for i in ids) for n, ids in found.items() if n != top}
    bottom = max(count, key=count.get, default=None)
    if bottom is not None and count[bottom]:
        # the dock is only hidden, but the panel's restarts move its size by a pixel: put back like the rest
        plan['dock'] = {'panel': bottom, 'size': xfconf_get('xfce4-panel', f'/panels/panel-{bottom}/size'),
                        'autohide': xfconf_get('xfce4-panel', f'/panels/panel-{bottom}/autohide-behavior')}
    if top is not None:
        menu = next((i for i in found[top] if types.get(i) == 'windowmenu'), None)
        added = menu is None
        menu = max(types, default=0) + 1 if added else menu
        expanding = {i for i in found[top] if types.get(i) == 'separator'
                     and xfconf_get('xfce4-panel', f'/plugins/plugin-{i}/expand') == 'true'}
        plan['top'] = {'panel': top, 'ids': found[top], 'menu': menu, 'added': added,
                       'phone': top_ids(found[top], types, expanding, menu)}
    return plan


def home_pattern(display: str) -> str:
    return rf'phone_home\.py {display}( |$)'


def manager_env() -> dict[str, str] | None:
    """How to reach the person's systemd manager (it runs at every login, and lingers for browser users)."""
    runtime = f'/run/user/{os.getuid()}'
    if not Path(runtime, 'bus').exists():
        return None
    return {'XDG_RUNTIME_DIR': runtime, 'DBUS_SESSION_BUS_ADDRESS': f'unix:path={runtime}/bus'}


def program_command(argv: list[str]) -> list[str]:
    """`argv` in a scope of its own, so that it outlives the start page and its service. The program keeps
    the session's environment (its session bus may not be the manager's)."""
    manager = manager_env()
    if manager is None:
        return argv
    session = [f'{k}={os.environ[k]}' for k in manager if k in os.environ]
    return ['env', *[f'{k}={v}' for k, v in manager.items()], 'systemd-run', '--user', '--scope', '--quiet',
            '--collect', '--', 'env', *session, *argv]


def home_running(display: str) -> bool:
    return bool(out(['pgrep', '-u', str(os.getuid()), '-f', home_pattern(display)]))


def start_home(display: str, quiet: bool = False) -> bool:
    """The start page as a service of the person's own manager. Never as a child of this process: that is the
    desktop watch's, and its restart (every apply) would kill the page and whatever was started from it.
    False when it did not start; that is written to the journal unless quiet."""
    if home_running(display):
        return True
    manager = manager_env()
    unit = f'ws-phone-home-{re.sub(r"[^0-9]", "", display)}'
    argv = ['systemd-run', '--user', '--quiet', '--collect', f'--unit={unit}', '--', sys.executable, '-I',
            str(Path(__file__).resolve().parent / 'phone_home.py'), display]
    if manager is None or subprocess.run(argv, env={**os.environ, **manager}, check=False, timeout=15).returncode:
        if not quiet:
            print('phone format: the start page did not start (no systemd user manager?); the phone has the desktop',
                  file=sys.stderr)
        return False
    return True


def keep_home(display: str, path: Path, state: dict) -> None:
    """Looked at every few seconds: a start page that does not start is reported the first time only."""
    state['home_failed'] = not start_home(display, quiet=state.get('home_failed', False))
    save(path, state)


def stop_home(display: str) -> None:
    out(['pkill', '-u', str(os.getuid()), '-f', home_pattern(display)])


def cards() -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    if home_running(display):
        out(['pkill', '-USR1', '-u', str(os.getuid()), '-f', home_pattern(display)])
    elif found := windows():  # no start page: "Windows" goes to the next one, as it did before the cards
        active = re.search(r'# (0x[0-9a-f]+)', out(['xprop', '-root', '_NET_ACTIVE_WINDOW']))
        current = int(active.group(1), 16) if active else 0
        at = next((n for n, w in enumerate(found) if int(w, 16) == current), -1)
        out(['wmctrl', '-i', '-a', found[(at + 1) % len(found)]])
    return 0


def home_steps(showing: bool, on_program: bool) -> list[str]:
    """What "Home" asks of the window manager (`wmctrl -k`)."""
    if showing and not on_program:
        return ['off']  # on the start page already: back to the programs, as before
    return ['off', 'on'] if showing else ['on']


def show_home() -> int:
    showing = 'mode: ON' in out(['wmctrl', '-m'])
    found = re.search(r'# (0x[0-9a-f]+)', out(['xprop', '-root', '_NET_ACTIVE_WINDOW']))
    on_program = False
    if found and int(found.group(1), 16):
        kind = out(['xprop', '-id', found.group(1), '_NET_WM_WINDOW_TYPE'])
        on_program = '_TYPE_DESKTOP' not in kind and '_TYPE_DOCK' not in kind
    for step in home_steps(showing, on_program):
        out(['wmctrl', '-k', step])
    return 0


def state_file(display: str) -> Path:
    number = re.sub(r'\D', '', display.split('.')[0])
    return Path.home() / '.local/share/workstation' / f'phone-format-{number}.json'


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def save(path: Path, state: dict) -> None:
    if load(path) == state:
        return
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


def remember(state: dict) -> None:
    """Note what is about to be changed, once. Also for a state an earlier version saved: the workstation may
    be updated while a phone has the desktop."""
    for key, prop in (('close_key', CLOSE_KEY), ('cards_key', CARDS_KEY), ('home_key', HOME_KEY)):
        if key not in state:
            state[key] = xfconf_get('xfce4-keyboard-shortcuts', prop)
    if 'phone_only' not in state:
        state['phone_only'] = [[c, p, kind, xfconf_get(c, p)] for (c, p), (kind, _) in PHONE_ONLY.items()]
    top = state['panel']['top']
    if top and 'was' not in top:
        top['was'] = {k: xfconf_get('xfce4-panel', f'/panels/panel-{top["panel"]}/{k}') for k in TOP_PHONE}


def apply(css: tuple[int, int], mirror: str | None) -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    now = screen(display)
    if format_size(*css) is None or now is None:
        return 1
    path = state_file(display)
    state = load(path)
    if not (session_ready() if state is None else panel_running()):
        return 1  # a session still starting: asked again at the next look
    if state is None:  # save first: whatever happens next, restore knows the way back
        take_back_pending_panels(display)
        plan = plan_panels()
        if plan is None:
            return 1
        found, dialogs = places(), windows(dialog=True)
        state = {'before': {w: None if maximized(w) else found[w] for w in windows() if w in found},
                 'size': now[1], 'mirror': mirror, 'windows': [], 'seen': [], 'panel': plan,
                 'dialogs': {d: found[d][:2] for d in dialogs if d in found},
                 'xsettings': {p: xfconf_get('xsettings', p) for p in XSETTINGS},
                 'wm_theme': xfconf_get('xfwm4', '/general/theme')}
    remember(state)
    need = window_need()  # read at every set: a turn or a new start may make the desktop smaller again
    size = format_size(*css, need)
    wanted = f'{size[0]}x{size[1]}'
    state.update(mirror=mirror, css=list(css), seen=[], need=need, set=wanted)
    save(path, state)
    for (channel, prop), (kind, value) in PHONE_ONLY.items():
        xfconf_put(channel, prop, kind, value)
    maximize(state, path)  # before the screen shrinks: the window manager then keeps the old place for later
    set_screen(display, wanted)
    follow_mirror(mirror, wanted)
    for prop, (kind, value) in XSETTINGS.items():
        xfconf_put('xsettings', prop, kind, value)
    xfconf_put('xfce4-keyboard-shortcuts', CLOSE_KEY, 'string', f'python3 {Path(__file__).resolve()} close')
    xfconf_put('xfce4-keyboard-shortcuts', CARDS_KEY, 'string', f'python3 {Path(__file__).resolve()} cards')
    xfconf_put('xfce4-keyboard-shortcuts', HOME_KEY, 'string', f'python3 {Path(__file__).resolve()} home')
    if state['wm_theme'] == 'Default':
        xfconf_put('xfwm4', '/general/theme', 'string', 'Default-xhdpi')
    top = state['panel']['top']
    if top:
        if top['added']:
            xfconf_put('xfce4-panel', f'/plugins/plugin-{top["menu"]}', 'string', 'windowmenu')
        put_ids(f'/panels/panel-{top["panel"]}/plugin-ids', top['phone'])
        for key, value in TOP_PHONE.items():
            xfconf_put('xfce4-panel', f'/panels/panel-{top["panel"]}/{key}', 'uint', value)
    restart_panel()
    maximize(state, path)  # windows whose minimum size did not fit the old screen
    fit_dialogs(*size)
    keep_home(display, path, state)
    return 0


def panel_settings(top: dict | None, bottom: dict | None) -> list[list]:
    """[panel, key, value] of the sizes and hiding the panels had before the phone."""
    wanted = [[top['panel'], k, v] for k, v in top.get('was', {}).items()] if top else []
    if bottom:
        wanted += [[bottom['panel'], 'size', bottom['size']], [bottom['panel'], 'autohide-behavior', bottom['autohide']]]
    return wanted


def put_panels(wanted: list[list]) -> None:
    for panel, key, value in wanted:
        xfconf_put('xfce4-panel', f'/panels/panel-{panel}/{key}', 'uint', value)


def put_panels_later(wanted: list[list]) -> None:
    """The restarting panel writes its own sizes as it quits, a pixel off: they are said again once it is back,
    in a process of its own, so that nobody (a Moonlight start) waits for it."""
    subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), 'panels', json.dumps(wanted)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def pending_panels(display: str) -> Path:
    """The panel sizes of a restore that have yet to be said again."""
    return state_file(display).with_suffix('.panels.json')


def take_back_pending_panels(display: str) -> None:
    """A phone that is back before that happened would note the shifted sizes as the person's own."""
    path = pending_panels(display)
    try:
        if time.time() - path.stat().st_mtime < PANELS_PENDING_SECONDS:
            put_panels(json.loads(path.read_text()))
    except (OSError, ValueError):
        pass
    path.unlink(missing_ok=True)


def panels_again(wanted: list[list]) -> int:
    time.sleep(PANEL_SECONDS)
    display = os.environ.get('DISPLAY', '').split('.')[0]
    with locked():
        if load(state_file(display)) is None:  # not for a phone that is back
            put_panels(wanted)
            pending_panels(display).unlink(missing_ok=True)
    return 0


def restore() -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    path = state_file(display)
    state = load(path)
    if state is None:
        return 0
    stop_home(display)  # first: the computer's desktop is not to wait behind the start page
    # Running programs take a cursor size only when it is above 0 (GDK): the default (0 or unset) would leave
    # them with the phone's large cursor. So the normal size is said first, and the person's setting comes back.
    default_cursor = state['xsettings'][CURSOR] in (None, '0')
    said = time.monotonic()
    for prop, (kind, _) in XSETTINGS.items():
        value = str(CURSOR_SIZE) if default_cursor and prop == CURSOR else state['xsettings'][prop]
        xfconf_put('xsettings', prop, kind, value)
    if state['wm_theme'] == 'Default':
        xfconf_put('xfwm4', '/general/theme', 'string', 'Default')
    for channel, prop, kind, value in state.get('phone_only', []):
        xfconf_put(channel, prop, kind, value)
    top, bottom = state['panel']['top'], state['panel'].get('dock')
    if top:
        put_ids(f'/panels/panel-{top["panel"]}/plugin-ids', top['ids'])
        if top['added']:
            xfconf_put('xfce4-panel', f'/plugins/plugin-{top["menu"]}', 'string', None)
    sizes = panel_settings(top, bottom)
    put_panels(sizes)
    set_screen(display, state['size'])
    follow_mirror(state['mirror'], state['size'])
    for window in state['windows']:
        out(['wmctrl', '-i', '-r', window, '-b', f'remove,{MAXIMIZED}'])
    still_open = places()
    for window, (x, y) in state.get('dialogs', {}).items():
        if window in still_open:
            move(window, x, y)
    place_windows(state, state['size'])
    xfconf_put('xfce4-keyboard-shortcuts', CLOSE_KEY, 'string', state.get('close_key'))
    if 'cards_key' in state:
        xfconf_put('xfce4-keyboard-shortcuts', CARDS_KEY, 'string', state['cards_key'])
    if 'home_key' in state:
        xfconf_put('xfce4-keyboard-shortcuts', HOME_KEY, 'string', state['home_key'])
    out(['wmctrl', '-k', 'off'])  # a computer is not handed a desktop with every window hidden
    if default_cursor:
        time.sleep(max(0.0, RESIZE_SECONDS - (time.monotonic() - said)))  # until the programs have the normal size
        xfconf_put('xsettings', CURSOR, 'int', state['xsettings'][CURSOR])
    restart_panel()
    path.unlink(missing_ok=True)
    pending_panels(display).write_text(json.dumps(sizes))
    put_panels_later(sizes)
    return 0


def tidy(css: tuple[int, int], mirror: str | None) -> int:
    display = os.environ.get('DISPLAY', '').split('.')[0]
    path = state_file(display)
    state = load(path)
    if state is None:
        return RESTORED_ELSEWHERE
    now = screen(display)
    if format_size(*css) is None or now is None:
        return 1
    if now[1] != state.get('set'):  # the session or the console started again
        return apply(css, mirror)
    need = [max(a, b) for a, b in zip(state.get('need', [0, 0]), window_need())]  # grows only
    size = format_size(*css, need)
    wanted = f'{size[0]}x{size[1]}'
    if wanted != now[1]:  # a program that needs more: larger in the same shape, panels stay
        state.update(need=need, set=wanted, seen=[])
        save(path, state)
        set_screen(display, wanted)
    follow_mirror(mirror, wanted)
    maximize(state, path)
    fit_dialogs(*size)
    keep_home(display, path, state)  # again, should it have ended
    return 0


def close() -> int:
    """Close the window in front if it is a program's or a dialog; the desktop and the panels stay."""
    found = re.search(r'# (0x[0-9a-f]+)', out(['xprop', '-root', '_NET_ACTIVE_WINDOW']))
    if found and int(found.group(1), 16):
        kind = out(['xprop', '-id', found.group(1), '_NET_WM_WINDOW_TYPE'])
        if '_TYPE_DESKTOP' not in kind and '_TYPE_DOCK' not in kind:
            out(['wmctrl', '-i', '-c', found.group(1)])
    return 0


def main(argv: list[str]) -> int:
    args = argv[1:]
    if args == ['close']:
        return close()
    if args == ['home']:
        return show_home()
    if args[:1] == ['panels'] and len(args) == 2:
        return panels_again(json.loads(args[1]))
    if args == ['cards']:
        return cards()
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

#!/usr/bin/env python3
"""The start page and the window cards of the phone format (run as the session's user).

    phone_home.py DISPLAY

Started by phone_format.py while the desktop has the phone's shape and stopped by its restore; it also ends
by itself once the saved state is gone, so nothing of it can stay on a computer's desktop.

The start page is a window of type DESKTOP: programs cover it, the "Home" key (show desktop) brings it up.
It has the dock's programs as large tiles, all programs, the clock and logging out. The dock is taken off
the screen while this runs; the top panel (network, sound, notifications) hides under programs and shows on the start page.
SIGUSR1 (the "Windows" key) shows the open windows as cards.
"""
from __future__ import annotations

import ctypes
import json
import locale
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dock  # noqa: E402
import phone_format  # noqa: E402

ALL_APPS_WIDE = 700  # from this logical width on: six tiles in a row instead of two


def columns(width: int) -> int:
    return 6 if width >= ALL_APPS_WIDE else 2


def dock_launchers(listing: str) -> list[tuple[str, str]]:
    """(plugin, desktop file) of the panels' launchers, in the dock's order, from `xfconf-query -c xfce4-panel -lv`."""
    types, items, panels = {}, {}, []
    for line in listing.splitlines():
        cols = line.split(None, 1)
        if len(cols) < 2:
            continue
        prop, value = cols[0], cols[1].strip()
        if m := re.match(r'^/plugins/plugin-(\d+)$', prop):
            types[m.group(1)] = value
        elif m := re.match(r'^/plugins/plugin-(\d+)/items$', prop):
            items[m.group(1)] = re.findall(r'[^\[\],\s]+\.desktop', value)
        elif re.match(r'^/panels/panel-\d+/plugin-ids$', prop):
            panels.append(re.findall(r'\d+', value))
    found = []
    for ids in panels:
        for i in ids:
            if types.get(i) == 'launcher' and items.get(i) and items[i][0] not in [name for _, name in found]:
                found.append((i, items[i][0]))
    return found


def app_of(wm_class: str, apps: dict[str, tuple[str, str]]) -> str | None:
    """The desktop file id of a window's WM_CLASS ('instance.Class'); `apps` maps id -> (StartupWMClass, name)."""
    names = {n.lower() for n in wm_class.split('.') if n}
    names.add(wm_class.lower())
    for app_id, (startup, _) in apps.items():
        if startup and startup.lower() in names:
            return app_id
    for app_id in apps:
        stem = app_id[:-len('.desktop')].lower()
        if stem in names or stem.rsplit('.', 1)[-1] in names:
            return app_id
    return None


def open_windows(listing: str) -> list[tuple[str, str, str]]:
    """(window, WM_CLASS, title) of the program windows and dialogs in `wmctrl -lx` (not panels and desktop: -1)."""
    found = []
    for line in listing.splitlines():
        cols = line.split(None, 4)
        if len(cols) >= 4 and cols[1] != '-1' and not line.endswith(phone_format.CARDS_TITLE):
            found.append((cols[0], cols[2], cols[4] if len(cols) > 4 else cols[2]))
    return found


def session_env(display: str) -> dict[str, str]:
    """The environment of the Xfce session of `display`: what a program started from the menu would get."""
    for pid in dock.session_pids():
        env = dock.environ_of(pid)
        if env.get('DISPLAY', '').split('.')[0] == display:
            return env
    return {}


def ask_log_out(Gtk, parent, text) -> None:
    """Ask, then end this session. Not Xfce's own dialog: it also offers to restart or shut down the workstation,
    which ends everybody's session (that stays in the applications menu)."""
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
                               buttons=Gtk.ButtonsType.NONE, text=text('Abmelden?', 'Log out?'))
    dialog.format_secondary_text(text('Deine Programme in dieser Sitzung werden beendet.',
                                      'Your programs in this session are closed.'))
    dialog.add_button(text('Abbrechen', 'Cancel'), Gtk.ResponseType.CANCEL)
    dialog.add_button(text('Abmelden', 'Log out'), Gtk.ResponseType.OK)

    def answered(box, response) -> None:
        box.destroy()
        if response == Gtk.ResponseType.OK:
            subprocess.Popen(['xfce4-session-logout', '--logout'])

    dialog.connect('response', answered)
    dialog.show_all()


def run(display: str) -> int:
    os.environ.update(session_env(display))
    os.environ['DISPLAY'] = display
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    import cairo
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango

    try:
        locale.setlocale(locale.LC_ALL, '')
    except locale.Error:
        pass
    german = os.environ.get('LANG', '').startswith('de')
    text = (lambda de, en: de if german else en)
    state_path = phone_format.state_file(display)
    try:
        theme = json.loads((Path.home() / '.local/share/workstation/theme.json').read_text())
    except (OSError, ValueError):
        theme = None

    css = b'''
    .ws-home, .ws-cards { background-color: @theme_bg_color; }
    .ws-home button, .ws-cards button { border-radius: 8px; min-height: 48px; min-width: 48px; }
    .ws-clock { font-size: 40px; }
    .ws-date { font-size: 15px; opacity: .7; }
    .ws-name { font-size: 17px; }
    '''
    if theme:  # the theme's own colours, square like its windows
        p = theme['palette']
        css += f'''
        .ws-home button, .ws-cards button {{ background-image: none; background-color: alpha({p['deep']}, .92);
            border: 2px solid {p['lilac']}; border-radius: 0; color: {p['cream']}; text-shadow: none; box-shadow: none; }}
        .ws-home button:active, .ws-cards button:active {{ background-color: {p['lilac']}; }}
        .ws-home label, .ws-cards label {{ color: {p['cream']}; font-family: "{theme['font']}", monospace; }}
        .ws-cards {{ background-color: alpha({p['void']}, .96); }}
        '''.encode()
    provider = Gtk.CssProvider()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def all_apps() -> dict:
        return {a.get_id(): a for a in Gio.AppInfo.get_all() if a.get_id()}

    def icon(app, size: int) -> Gtk.Image:
        gicon = app.get_icon() if app else None
        image = Gtk.Image.new_from_gicon(gicon or Gio.ThemedIcon.new('application-x-executable'), Gtk.IconSize.DIALOG)
        image.set_pixel_size(size)
        return image

    def label(value: str, style: str, lines: int = 2) -> Gtk.Label:
        out = Gtk.Label(label=value)
        out.set_line_wrap(True)
        out.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        out.set_lines(lines)
        out.set_ellipsize(Pango.EllipsizeMode.END)
        out.set_justify(Gtk.Justification.CENTER)
        out.get_style_context().add_class(style)
        return out

    def tile(picture, name: str, action) -> Gtk.Button:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        if picture:
            box.pack_start(picture, False, False, 0)
        box.pack_start(label(name, 'ws-name'), False, False, 0)
        out = Gtk.Button()
        out.add(box)
        out.set_size_request(-1, 130 if picture else 56)
        out.connect('clicked', lambda *_: action())
        return out

    def scrolled(child) -> Gtk.ScrolledWindow:
        out = Gtk.ScrolledWindow()
        out.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        out.add(child)
        return out

    def grid(buttons: list, width: int) -> Gtk.Grid:
        out = Gtk.Grid(column_spacing=12, row_spacing=12, column_homogeneous=True)
        out.set_hexpand(True)
        n = columns(width)
        for i, b in enumerate(buttons):
            b.set_hexpand(True)
            out.attach(b, i % n, i // n, 1, 1)
        return out

    screen = Gdk.Screen.get_default()

    # --- the start page ----------------------------------------------------------------------------------------
    home = Gtk.Window(title='ws-phone-home')
    home.set_decorated(False)
    home.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
    home.set_skip_taskbar_hint(True)
    home.set_app_paintable(True)
    home.stick()
    home.get_style_context().add_class('ws-home')
    home.connect('delete-event', lambda *_: True)  # Alt+F4 must not end it
    state = {'page': 'start', 'built': None, 'scene': None}

    def scene(width: int, height: int):
        """The theme's still picture, painted once per size."""
        if not theme:
            return None
        key = (width, height)
        if state['scene'] is None or state['scene'][0] != key:
            import themes
            from themes import art
            art.use(themes.load(theme['theme']))
            cell = art.cell_for(width)
            cols, rows = -(-width // cell), -(-height // cell)
            rgb, _ = art.render_scene((theme.get('wallpaper') or {}).get('scene') or 'space', cols, rows)
            bgra = bytearray(cols * rows * 4)
            bgra[0::4], bgra[1::4], bgra[2::4], bgra[3::4] = rgb[2::3], rgb[1::3], rgb[0::3], b'\xff' * (cols * rows)
            surface = cairo.ImageSurface.create_for_data(bgra, cairo.FORMAT_RGB24, cols, rows, cols * 4)
            state['scene'] = (key, surface, cell, bgra)
        return state['scene']

    def paint(widget, cr) -> bool:
        found = scene(widget.get_allocated_width(), widget.get_allocated_height())
        if found:
            cr.save()
            cr.scale(found[2], found[2])
            cr.set_source_surface(found[1], 0, 0)
            cr.get_source().set_filter(cairo.FILTER_NEAREST)
            cr.paint()
            cr.restore()
        else:
            Gtk.render_background(widget.get_style_context(), cr, 0, 0, widget.get_allocated_width(),
                                  widget.get_allocated_height())
        return False

    home.connect('draw', paint)

    def launch(app) -> None:
        try:
            subprocess.Popen(phone_format.program_command(['gio', 'launch', app.get_filename()]),
                             stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            print(f'phone home: {app.get_id()}: {exc}', file=sys.stderr, flush=True)
        show('start')

    clock = label('', 'ws-clock', 1)
    date = label('', 'ws-date', 1)

    def tick_clock() -> None:
        clock.set_text(time.strftime('%H:%M'))
        date.set_text(f'{time.strftime("%a %d %b")} · {os.environ.get("USER", "")}')

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    body.set_border_width(16)
    body.set_margin_top(32)  # under the top panel
    head = Gtk.Box(spacing=12)
    times = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for item in (clock, date):
        item.set_halign(Gtk.Align.START)
        times.pack_start(item, False, False, 0)
    head.pack_start(times, False, False, 0)
    leave = Gtk.Button.new_from_icon_name('system-log-out-symbolic', Gtk.IconSize.DND)
    leave.set_tooltip_text(text('Abmelden', 'Log out'))
    leave.set_valign(Gtk.Align.START)
    leave.connect('clicked', lambda *_: ask_log_out(Gtk, home, text))
    head.pack_end(leave, False, False, 0)
    body.pack_start(head, False, False, 0)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    body.pack_start(content, True, True, 0)
    home.add(body)

    def show(page: str) -> None:
        state['page'], state['built'] = page, None
        build()

    def docked_app(plugin: str, name: str, apps: dict):
        """Xfce's own launchers keep their copy of the desktop file beside the panel's settings."""
        own = Path.home() / '.config/xfce4/panel' / f'launcher-{plugin}' / name
        return Gio.DesktopAppInfo.new_from_filename(str(own)) if own.is_file() else apps.get(name)

    def build() -> None:
        width = screen.get_width()
        apps = all_apps()
        docked = dock_launchers(dock.xq('-lv', env=dict(os.environ)))
        shown = [app for plugin, name in docked if (app := docked_app(plugin, name, apps))]
        if state['page'] == 'all':
            shown = sorted((a for a in apps.values() if a.should_show()), key=lambda a: a.get_display_name().lower())
        key = (state['page'], columns(width), tuple(a.get_id() or a.get_display_name() for a in shown))
        if state['built'] == key:
            return
        state['built'] = key
        for child in content.get_children():
            child.destroy()
        buttons = [tile(icon(a, 64), a.get_display_name(), lambda a=a: launch(a)) for a in shown]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        more = tile(None, text('‹ Start', '‹ Start') if state['page'] == 'all' else text('Alle Apps', 'All apps'),
                    lambda: show('start' if state['page'] == 'all' else 'all'))
        if state['page'] == 'all':
            box.pack_start(more, False, False, 0)
            box.pack_start(grid(buttons, width), False, False, 0)
        else:
            box.pack_start(grid(buttons, width), False, False, 0)
            box.pack_start(more, False, False, 0)
        content.pack_start(scrolled(box), True, True, 0)
        content.show_all()

    # --- the cards of the open windows -------------------------------------------------------------------------
    cards = Gtk.Window(title=phone_format.CARDS_TITLE)
    cards.set_decorated(False)
    cards.set_skip_taskbar_hint(True)
    cards.set_keep_above(True)
    cards.get_style_context().add_class('ws-cards')

    def hide_cards(*_) -> bool:
        cards.hide()
        return True

    cards.connect('delete-event', hide_cards)
    cards.connect('focus-out-event', lambda *_: hide_cards() and False)
    # "Home" minimizes it like any window: then it is done, not waiting to come back
    cards.connect('window-state-event',
                  lambda _w, e: bool(e.new_window_state & Gdk.WindowState.ICONIFIED) and not hide_cards())

    def act(argv: list[str], again: bool = False) -> None:
        cards.hide()
        subprocess.run(argv, check=False)
        if again:
            GLib.timeout_add(600, lambda: show_cards() and False)

    def show_cards() -> bool:
        for child in cards.get_children():
            child.destroy()
        apps = all_apps()
        known = {i: (a.get_startup_wm_class() or '', a.get_display_name()) for i, a in apps.items()
                 if isinstance(a, Gio.DesktopAppInfo)}
        found = open_windows(phone_format.out(['wmctrl', '-lx']))
        items = []
        for window, wm_class, title in found:
            app_id = app_of(wm_class, known)
            open_it = tile(icon(apps.get(app_id), 64), title, lambda w=window: act(['wmctrl', '-i', '-a', w]))
            close_it = Gtk.Button(label=text('✕ Schließen', '✕ Close'))
            close_it.connect('clicked', lambda *_, w=window: act(['wmctrl', '-i', '-c', w], again=True))
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            card.pack_start(open_it, True, True, 0)
            card.pack_start(close_it, False, False, 0)
            items.append(card)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(16)
        count = len(items)
        head = label(text('1 offenes Fenster', '1 open window') if count == 1 else
                     text(f'{count} offene Fenster', f'{count} open windows') if count else
                     text('Keine offenen Fenster', 'No open windows'), 'ws-name', 1)
        box.pack_start(head, False, False, 0)
        box.pack_start(scrolled(grid(items, screen.get_width())), True, True, 0)
        back = Gtk.Button(label=text('Zurück', 'Back'))
        back.connect('clicked', hide_cards)
        box.pack_start(back, False, False, 0)
        cards.add(box)
        box.show_all()
        cards.fullscreen()
        cards.present()
        return True

    def toggle_cards() -> bool:
        if cards.get_visible():
            hide_cards()
        else:
            show_cards()
        return True

    # --- the dock goes off the screen; the panel's restart in restore brings it back ---------------------------
    x11 = ctypes.CDLL('libX11.so.6')
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XUnmapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    connection = x11.XOpenDisplay(display.encode())

    def hide_dock() -> None:
        for line in phone_format.out(['wmctrl', '-lxG']).splitlines():
            cols = line.split()
            if len(cols) > 6 and cols[6].startswith('xfce4-panel.') and int(cols[3]) > screen.get_height() // 2:
                x11.XUnmapWindow(connection, int(cols[0], 16))
                x11.XFlush(connection)

    def place() -> None:
        width, height = screen.get_width(), screen.get_height()
        home.resize(width, height)
        home.move(0, 0)
        build()

    def every_second() -> bool:
        if not state_path.exists():  # restored: nothing of the phone stays
            Gtk.main_quit()
            return False
        tick_clock()
        hide_dock()
        if tuple(home.get_size()) != (screen.get_width(), screen.get_height()):
            place()  # the window manager did not take the new size at once
        build()
        return True

    screen.connect('size-changed', lambda *_: GLib.idle_add(lambda: place() and False))
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, toggle_cards)
    tick_clock()
    place()
    home.show_all()
    GLib.timeout_add(1000, every_second)
    Gtk.main()
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not re.fullmatch(r':\d{1,3}', argv[1]):
        print(__doc__)
        return 2
    return run(argv[1])


if __name__ == '__main__':
    sys.exit(main(sys.argv))

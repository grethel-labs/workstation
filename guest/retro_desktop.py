#!/usr/bin/env python3
"""The animated desktop of a desktop theme (run as the user inside the Xfce session).

One borderless window of type DESKTOP shows the pixel-art scene of the theme (guest/themes/art.py), the things
that move on it (stars in layers, blinking windows, a train, a flying ship, shooting stars) and the widgets
(clock, system monitor, sound visualizer). It is made to be cheap over a VNC stream: the scene is painted once,
a tick (default 4 per second) only repaints the few cells where something changed, the monitor is redrawn every
two seconds and the visualizer only while there is sound. With `wallpaper.animated: false` nothing ticks: the
scene and the widgets stay still (the monitor and clock still update slowly).

    retro_desktop.py [--config FILE]     config: theme.json of the user
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import themes  # noqa: E402
from themes import art  # noqa: E402

LAYERS = ((0.06, 'far'), (0.14, 'mid'), (0.32, 'near'))   # cells per second, name
DIGITS = {   # 5x7 pixel digits for the clock
    '0': '01110 10001 10011 10101 11001 10001 01110', '1': '00100 01100 00100 00100 00100 00100 01110',
    '2': '01110 10001 00001 00010 00100 01000 11111', '3': '11110 00001 00001 01110 00001 00001 11110',
    '4': '00010 00110 01010 10010 11111 00010 00010', '5': '11111 10000 11110 00001 00001 10001 01110',
    '6': '00110 01000 10000 11110 10001 10001 01110', '7': '11111 00001 00010 00100 01000 01000 01000',
    '8': '01110 10001 10001 01110 10001 10001 01110', '9': '01110 10001 10001 01111 00001 00010 01100',
    ':': '00000 00100 00100 00000 00100 00100 00000'}


class Sky:
    """Everything that moves on the scene, on the cell grid; pure logic (no GUI), so it can be tested."""

    def __init__(self, cols: int, rows: int, actors: dict | None = None, count: int | None = None, seed: int = 11) -> None:
        self.cols, self.rows = cols, rows
        self.rng = random.Random(seed)
        actors = actors or {}
        self.star_rows = max(4, min(rows, actors.get('star_rows', rows)))
        count = count if count is not None else max(24, cols * self.star_rows // 1800)
        self.stars = []   # [x (float), y, layer index, twinkling]
        for _ in range(count):
            layer = self.rng.choices(range(3), weights=(5, 3, 2))[0]
            self.stars.append([self.rng.uniform(0, cols), self.rng.randrange(self.star_rows), layer, False])
        self.windows = [[x, y, tuple(lit), tuple(dark), True] for x, y, lit, dark in actors.get('windows', [])]
        self.beacons = [[x, y, True] for x, y in actors.get('beacons', [])]
        self.rail_y = actors.get('rail_y', 0)
        self.train: list[float] | None = None   # x of the head
        self.ship: list[float] | None = None    # x, y
        self.meteor: list[float] | None = None  # x, y, steps left
        self.next_train, self.next_ship, self.next_meteor = (self.rng.uniform(8, 20), self.rng.uniform(10, 30),
                                                             self.rng.uniform(15, 45))
        self.clock = 0.0
        self.ticks = 0

    def step(self, dt: float) -> list[tuple[int, int, int, int]]:
        """Advance by dt seconds; return the dirty cell rectangles (x, y, w, h)."""
        dirty: list[tuple[int, int, int, int]] = []
        self.clock += dt
        self.ticks += 1
        rate = dt * 4
        for star in self.stars:
            old = int(star[0])
            star[0] = (star[0] - LAYERS[star[2]][0] * dt) % self.cols
            if int(star[0]) != old:
                dirty += [(old, star[1], 1, 1), (int(star[0]), star[1], 1, 1)]
            if self.rng.random() < 0.025 * rate:
                star[3] = not star[3]
                dirty.append((int(star[0]), star[1], 1, 1))
        for w in self.windows:
            if self.rng.random() < 0.004 * rate:
                w[4] = not w[4]
                dirty.append((w[0], w[1], 1, 1))
        if self.ticks % max(1, round(1 / dt)) == 0:   # beacons blink about once a second
            for b in self.beacons:
                b[2] = not b[2]
                dirty.append((b[0], b[1], 1, 1))
        if self.rail_y and self.train is None and self.clock >= self.next_train:
            self.train = [-2.0]
        if self.train is not None:
            x = self.train[0]
            dirty.append((int(x) - 18, self.rail_y - 5, 22, 6))
            self.train[0] = x + 22 * dt
            dirty.append((int(self.train[0]) - 18, self.rail_y - 5, 22, 6))
            if self.train[0] - 18 > self.cols:
                self.train = None
                self.next_train = self.clock + self.rng.uniform(40, 90)
        if self.rail_y and self.ship is None and self.clock >= self.next_ship:
            self.ship = [-6.0, self.rng.uniform(4, self.star_rows * 0.7)]
        if self.ship is not None:
            x, y = self.ship
            dirty.append((int(x) - 1, int(y) - 1, 9, 4))
            self.ship[0] = x + 7 * dt
            dirty.append((int(self.ship[0]) - 1, int(y) - 1, 9, 4))
            if self.ship[0] > self.cols + 2:
                self.ship = None
                self.next_ship = self.clock + self.rng.uniform(50, 120)
        if self.meteor is None and self.clock >= self.next_meteor:
            self.meteor = [self.rng.uniform(self.cols * 0.3, self.cols * 0.9), self.rng.uniform(2, self.star_rows * 0.4), 12]
        if self.meteor is not None:
            x, y, left = self.meteor
            dirty.append((int(x) - 1, int(y) - 6, 14, 9))
            self.meteor = [x - 2.5, y + 1.2, left - 1]
            dirty.append((int(x - 2.5) - 1, int(y + 1.2) - 6, 14, 9))
            if left <= 1:
                self.meteor = None
                self.next_meteor = self.clock + self.rng.uniform(25, 70)
        return dirty

    def meteor_cells(self) -> list[tuple[int, int, int]]:
        if self.meteor is None:
            return []
        x, y, _ = self.meteor
        return [(int(x + 2.5 * k), int(y - 1.2 * k), k) for k in range(5)]


def read_stats(prev: dict | None) -> dict:
    """CPU load (0..1), memory used and total (MiB), network rates (bytes/s), uptime; prev gives the deltas."""
    now = time.monotonic()
    cpu = [int(v) for v in Path('/proc/stat').read_text().split('\n', 1)[0].split()[1:]]
    idle, total = cpu[3] + cpu[4], sum(cpu)
    mem = {k: int(v.split()[0]) for k, v in (line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())}
    rx = tx = 0
    for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
        name, data = line.split(':', 1)
        if name.strip() != 'lo':
            f = data.split()
            rx, tx = rx + int(f[0]), tx + int(f[8])
    out = {'t': now, 'idle': idle, 'total': total, 'rx': rx, 'tx': tx, 'cpu': 0.0, 'down': 0.0, 'up': 0.0,
           'mem_used': (mem['MemTotal'] - mem['MemAvailable']) // 1024, 'mem_total': mem['MemTotal'] // 1024,
           'uptime': int(float(Path('/proc/uptime').read_text().split()[0]))}
    if prev:
        dt = max(0.001, now - prev['t'])
        dtotal = max(1, total - prev['total'])
        out['cpu'] = max(0.0, min(1.0, 1 - (idle - prev['idle']) / dtotal))
        out['down'], out['up'] = max(0, rx - prev['rx']) / dt, max(0, tx - prev['tx']) / dt
    return out


def human_rate(value: float) -> str:
    for unit in ('B', 'K', 'M', 'G'):
        if value < 1000 or unit == 'G':
            return f'{value:.0f}{unit}' if unit == 'B' else f'{value:.1f}{unit}'
        value /= 1024
    return ''


def uptime_text(seconds: int) -> str:
    d, rest = divmod(seconds, 86400)
    h, m = divmod(rest // 60, 60)
    return (f'{d}d ' if d else '') + f'{h:02d}:{m:02d}'


def bands(samples, bars: int = 20) -> list[float]:
    """Levels 0..1 of `bars` log-spaced frequency bands of a block of mono samples in -1..1 (numpy array)."""
    import numpy as np
    spec = np.abs(np.fft.rfft(samples * np.hanning(len(samples)))) / len(samples)
    edges = np.unique(np.geomspace(2, len(spec) - 1, bars + 1).astype(int))
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        v = float(spec[lo:max(hi, lo + 1)].mean())
        out.append(max(0.0, min(1.0, (float(np.log10(v + 1e-9)) + 3.6) / 2.2)))
    return out + [0.0] * (bars - len(out))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=str(Path.home() / '.local/share/workstation/theme.json'))
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text())
    manifest = themes.load(cfg['theme'])
    art.use(manifest)
    pal = manifest['palette']
    wall = cfg['wallpaper'] or {'scene': 'space', 'animated': False, 'fps': 4}
    fps = max(1, min(12, int(wall.get('fps', 4))))
    animated = bool(wall.get('animated'))
    widgets = cfg.get('widgets', [])

    Path.home().joinpath('.cache').mkdir(exist_ok=True)
    lock = open(Path.home() / '.cache' / 'ws-retro-desktop.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0   # already running

    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    import cairo
    from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo

    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    win.set_decorated(False)
    win.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
    win.set_skip_taskbar_hint(True)
    win.set_app_paintable(True)
    area = Gtk.DrawingArea()
    win.add(area)
    state: dict = {'bg': None, 'sky': None, 'cell': 4, 'stats': read_stats(None), 'levels': [0.0] * 20, 'shown': [0.0] * 20,
                   'font': manifest['font']}

    def rebuild() -> None:
        screen = Gdk.Screen.get_default()
        w, h = screen.get_width(), screen.get_height()
        cell = art.cell_for(w)
        cols, rows = -(-w // cell), -(-h // cell)
        win.resize(w, h)
        win.move(0, 0)
        cache = Path.home() / '.cache' / f'ws-scene-{wall["scene"]}-v{art.SCENE_VERSION}-{cols}x{rows}.json'
        try:
            data = json.loads(cache.read_text())
            rgb, actors = bytes.fromhex(data['rgb']), data['actors']
        except (OSError, ValueError, KeyError):
            rgb, actors = art.render_scene(wall['scene'], cols, rows)
            for old in cache.parent.glob('ws-scene-*'):
                old.unlink()
            cache.write_text(json.dumps({'rgb': rgb.hex(), 'actors': actors}))
        bgra = bytearray(cols * rows * 4)
        bgra[0::4], bgra[1::4], bgra[2::4], bgra[3::4] = rgb[2::3], rgb[1::3], rgb[0::3], b'\xff' * (cols * rows)
        state['bg'] = cairo.ImageSurface.create_for_data(bgra, cairo.FORMAT_RGB24, cols, rows, cols * 4)
        state['bgbuf'] = bgra
        state.update(cell=cell, cols=cols, rows=rows, sky=Sky(cols, rows, actors))
        area.queue_draw()

    def color(cr, c, alpha: float = 1.0) -> None:
        r, g, b = art.hex_rgb(c) if isinstance(c, str) else c
        cr.set_source_rgba(r / 255, g / 255, b / 255, alpha)

    def cells(cr, c, x, y, w=1, h=1, alpha: float = 1.0) -> None:
        cell = state['cell']
        color(cr, c, alpha)
        cr.rectangle(x * cell, y * cell, w * cell, h * cell)
        cr.fill()

    # --- widgets: a column on the right edge -------------------------------------------------------------------
    def layout() -> dict[str, tuple[int, int, int, int]]:
        width = win.get_size()[0]
        w, x, y = 300, width - 328, 28
        out = {}
        for name, h in (('clock', 100), ('sysinfo', 150), ('visualizer', 110)):
            if name in widgets:
                out[name] = (x, y, w, h)
                y += h + 16
        return out

    def text(cr, tx, ty, s, col, size: int = 12) -> int:
        lay = PangoCairo.create_layout(cr)
        lay.set_font_description(Pango.FontDescription(f'{state["font"]} {size}'))
        lay.set_text(s, -1)
        color(cr, col)
        cr.move_to(tx, ty)
        PangoCairo.show_layout(cr, lay)
        return lay.get_pixel_size()[0]

    def frame(cr, x, y, w, h, title: str) -> None:
        color(cr, pal['deep'], 0.93)
        cr.rectangle(x, y, w, h)
        cr.fill()
        for yy in range(y + 2, y + 22):   # title bar with pinstripes like the window frames
            color(cr, pal['lilac'] if yy % 2 == 0 else pal['purple'])
            cr.rectangle(x + 2, yy, w - 4, 1)
            cr.fill()
        color(cr, pal['grey'])
        cr.rectangle(x, y, w, 2)
        cr.rectangle(x, y, 2, h)
        cr.fill()
        color(cr, pal['void'])
        cr.rectangle(x, y + h - 2, w, 2)
        cr.rectangle(x + w - 2, y, 2, h)
        cr.fill()
        lay = PangoCairo.create_layout(cr)
        lay.set_font_description(Pango.FontDescription(f'{state["font"]} 12'))
        lay.set_text(title, -1)
        tw = lay.get_pixel_size()[0]
        color(cr, pal['lilac'])
        cr.rectangle(x + w // 2 - tw // 2 - 6, y + 2, tw + 12, 20)
        cr.fill()
        text(cr, x + w // 2 - tw // 2, y + 3, title, pal['cream'])

    def draw_clock(cr, x, y, w, h) -> None:
        frame(cr, x, y, w, h, 'TIME')
        now = time.localtime()
        s = time.strftime('%H:%M', now)
        px = 5                                   # a pixel of the digits is 5 screen pixels
        cx = x + (w - (len(s) * 6 * px - px)) // 2
        for ch in s:
            for ry, row in enumerate(DIGITS[ch].split()):
                for rx, bit in enumerate(row):
                    if bit == '1':
                        color(cr, pal['void'])
                        cr.rectangle(cx + rx * px + 2, y + 32 + ry * px + 2, px, px)
                        cr.fill()
                        color(cr, pal['cyan'] if ch != ':' else pal['amber'])
                        cr.rectangle(cx + rx * px, y + 32 + ry * px, px, px)
                        cr.fill()
            cx += 6 * px
        text(cr, x + 10, y + h - 20, time.strftime('%a %d %b %Y', now), pal['grey'])

    def draw_sysinfo(cr, x, y, w, h) -> None:
        frame(cr, x, y, w, h, 'SYSTEM')
        st = state['stats']

        def bar(by, label, frac, value):
            text(cr, x + 12, by, label, pal['cyan'])
            bx, bw, bh = x + 56, 150, 14
            color(cr, pal['void'])
            cr.rectangle(bx, by + 1, bw, bh)
            cr.fill()
            for i in range(int(frac * 15 + 0.5)):
                color(cr, pal['magenta'] if i > 11 else pal['cyan'] if i < 8 else pal['amber'])
                cr.rectangle(bx + 2 + i * 10, by + 3, 8, bh - 4)
                cr.fill()
            text(cr, bx + bw + 8, by, value, pal['cream'])

        bar(y + 32, 'CPU', st['cpu'], f'{st["cpu"] * 100:3.0f}%')
        bar(y + 54, 'MEM', st['mem_used'] / max(1, st['mem_total']), f'{st["mem_used"] / 1024:.1f}G')
        text(cr, x + 12, y + 80, 'NET', pal['cyan'])
        text(cr, x + 56, y + 80, f'v {human_rate(st["down"]):>6}  ^ {human_rate(st["up"]):>6}', pal['cream'])
        text(cr, x + 12, y + 102, 'UP', pal['cyan'])
        text(cr, x + 56, y + 102, uptime_text(st['uptime']), pal['cream'])
        text(cr, x + 12, y + 124, os.uname().nodename[:26], pal['grey'])

    def draw_visualizer(cr, x, y, w, h) -> None:
        frame(cr, x, y, w, h, 'SOUND')
        n = len(state['shown'])
        bw = (w - 28) // n
        color(cr, pal['void'])
        cr.rectangle(x + 10, y + 28, w - 20, h - 38)
        cr.fill()
        for i, v in enumerate(state['shown']):
            for s in range(int(v * 8 + 0.5)):
                color(cr, pal['magenta'] if s > 5 else pal['amber'] if s > 3 else pal['cyan'])
                cr.rectangle(x + 14 + i * bw, y + h - 14 - (s + 1) * 8, bw - 2, 6)
                cr.fill()

    drawers = {'clock': draw_clock, 'sysinfo': draw_sysinfo, 'visualizer': draw_visualizer}

    def on_draw(_widget, cr) -> bool:
        if state['bg'] is None:
            return False
        clip = cr.clip_extents()
        cr.save()
        cr.scale(state['cell'], state['cell'])
        cr.set_source_surface(state['bg'], 0, 0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST)
        cr.paint()
        cr.restore()
        cell, sky = state['cell'], state['sky']

        def seen(x, y, w=1, h=1) -> bool:
            return not (x * cell + w * cell < clip[0] or x * cell > clip[2] or y * cell + h * cell < clip[1] or y * cell > clip[3])

        for x, y, lit, dark, on in sky.windows:
            if seen(x, y):
                cells(cr, lit if on else dark, x, y)
        for x, y, on in sky.beacons:
            if seen(x, y):
                cells(cr, pal['red'] if on else pal['void'], x, y)
        for sx, sy, layer, twinkle in sky.stars:
            if not seen(int(sx), sy):
                continue
            name = LAYERS[layer][1]
            cells(cr, {'far': pal['purple'], 'mid': pal['grey'], 'near': pal['cream']}[name] if twinkle
                  else {'far': pal['grey'], 'mid': pal['cream'], 'near': pal['ice']}[name], int(sx), sy)
            if layer == 2 and not twinkle:   # the near stars shine as little crosses
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    cells(cr, pal['ice'], int(sx) + dx, sy + dy, alpha=0.55)
        if sky.train is not None and seen(int(sky.train[0]) - 18, sky.rail_y - 5, 22, 6):
            head = int(sky.train[0])
            for car in range(3):
                left = head - 6 * (car + 1) - car
                cells(cr, pal['purple'], left, sky.rail_y - 4, 6, 3)
                cells(cr, pal['void'], left, sky.rail_y - 4, 6, 1)
                for k in range(1, 6, 2):
                    cells(cr, pal['amber'], left + k - 1, sky.rail_y - 3, 1, 1)
            cells(cr, pal['magenta'], head - 1, sky.rail_y - 4, 3, 3)
            cells(cr, pal['ice'], head + 1, sky.rail_y - 3, 1, 1)
        if sky.ship is not None and seen(int(sky.ship[0]) - 1, int(sky.ship[1]) - 1, 9, 4):
            sx, sy = int(sky.ship[0]), int(sky.ship[1])
            cells(cr, pal['grey'], sx, sy, 5, 1)
            cells(cr, pal['cream'], sx + 1, sy - 1, 3, 1)
            cells(cr, pal['red'] if int(sky.clock * 2) % 2 else pal['amber'], sx + 2, sy + 1, 1, 1)
        for mx, my, k in sky.meteor_cells():
            cells(cr, pal['cream'] if k == 0 else pal['ice'], mx, my, alpha=1 - k * 0.2)
        for name, (wx, wy, ww, wh) in layout().items():
            if not (wx > clip[2] or wy > clip[3] or wx + ww < clip[0] or wy + wh < clip[1]):
                drawers[name](cr, wx, wy, ww, wh)
        return False

    def tick() -> bool:
        sky, cell = state['sky'], state['cell']
        if sky is not None:
            for x, y, w, h in sky.step(1.0 / fps):
                area.queue_draw_area((x - 1) * cell, (y - 1) * cell, (w + 2) * cell, (h + 2) * cell)
        return True

    def slow_tick() -> bool:
        state['stats'] = read_stats(state['stats'])
        for name in ('sysinfo', 'clock'):
            if name in layout():
                area.queue_draw_area(*layout()[name])
        return True

    # --- sound: the monitor of the default output, read with parec; redrawn only while there is sound -----------
    def start_audio() -> None:
        try:
            import numpy as np
            proc = subprocess.Popen(['parec', '--format=s16le', '--rate=22050', '--channels=1', '--latency-msec=60',
                                     '-d', '@DEFAULT_MONITOR@'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except (OSError, ImportError):
            return
        os.set_blocking(proc.stdout.fileno(), False)
        buf = bytearray()

        def readable(fd, cond) -> bool:
            try:
                data = os.read(fd, 8192)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if not data:
                return False
            buf.extend(data)
            if len(buf) >= 2048:
                block = np.frombuffer(bytes(buf[-2048:]), dtype='<i2').astype('float32') / 32768.0
                del buf[:]
                new = bands(block, len(state['shown']))
                shown = [max(n, o * 0.8) if n > 0.02 or o > 0.05 else 0.0 for n, o in zip(new, state['shown'])]
                if shown != state['shown']:
                    state['shown'] = shown
                    if 'visualizer' in layout():
                        area.queue_draw_area(*layout()['visualizer'])
            return True

        GLib.io_add_watch(proc.stdout.fileno(), GLib.IO_IN | GLib.IO_HUP, readable)

    area.connect('draw', on_draw)
    Gdk.Screen.get_default().connect('size-changed', lambda *_: GLib.idle_add(rebuild))
    # scaling by two (the phone format) starts after the screen has its new size, and that size stays the same
    win.connect('notify::scale-factor', lambda *_: GLib.idle_add(rebuild))
    win.connect('delete-event', lambda *_: True)  # Alt+F4 on the empty desktop must not end the desktop
    win.connect('destroy', Gtk.main_quit)
    rebuild()
    win.show_all()
    state['stats'] = read_stats(None)
    if animated:
        GLib.timeout_add(int(1000 / fps), tick)
    if widgets:
        GLib.timeout_add(2000, slow_tick)
    if 'visualizer' in widgets:
        start_audio()
    Gtk.main()
    return 0


if __name__ == '__main__':
    sys.exit(main())

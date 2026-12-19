#!/usr/bin/env python3
"""The animated desktop of the retro-space theme (run as the user inside the Xfce session).

One borderless window of type DESKTOP shows the pixel-art backdrop (themes.scene), drifting stars in three
layers (slow parallax), twinkling and now and then a shooting star, and a small system monitor in the
theme's style. It is made to be cheap over a VNC stream: the backdrop is painted once, a tick (default
4 per second) only repaints the few cells where a star moved or twinkled, and the monitor is redrawn every
two seconds. With `animated: false` in the config this program is not started at all (a still wallpaper
is used instead).

    retro_desktop.py [--config FILE] [--stats SECONDS]   run (config: theme.json of the user)
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import themes  # noqa: E402

LAYERS = ((0.06, 'far'), (0.14, 'mid'), (0.32, 'near'))   # cells per second, name
STAR_COLORS = {'far': themes.PAL['grey'], 'mid': themes.PAL['cream'], 'near': themes.PAL['ice']}
TWINKLE = {'far': themes.PAL['purple'], 'mid': themes.PAL['grey'], 'near': themes.PAL['cream']}


class Sky:
    """Moving stars on the cell grid; pure logic (no GUI), so it can be tested."""

    def __init__(self, cols: int, rows: int, count: int | None = None, seed: int = 11) -> None:
        self.cols, self.rows = cols, rows
        self.rng = random.Random(seed)
        count = count if count is not None else max(24, cols * rows // 1800)
        self.stars = []   # [x (float), y, layer index, twinkling]
        for _ in range(count):
            layer = self.rng.choices(range(3), weights=(5, 3, 2))[0]
            self.stars.append([self.rng.uniform(0, cols), self.rng.randrange(rows), layer, False])
        self.meteor: list[float] | None = None   # x, y, ticks left
        self.next_meteor = self.rng.uniform(15, 45)
        self.clock = 0.0

    def step(self, dt: float) -> list[tuple[int, int, int, int]]:
        """Advance by dt seconds; return the dirty cell rectangles (x, y, w, h)."""
        dirty: list[tuple[int, int, int, int]] = []
        self.clock += dt
        for star in self.stars:
            old = int(star[0])
            star[0] = (star[0] - LAYERS[star[2]][0] * dt) % self.cols
            if int(star[0]) != old:
                dirty += [(old, star[1], 1, 1), (int(star[0]), star[1], 1, 1)]
            if self.rng.random() < 0.025 * dt * 4:
                star[3] = not star[3]
                dirty.append((int(star[0]), star[1], 1, 1))
        if self.meteor is None and self.clock >= self.next_meteor:
            self.meteor = [self.rng.uniform(self.cols * 0.3, self.cols * 0.9), self.rng.uniform(2, self.rows * 0.4), 12]
        if self.meteor is not None:
            x, y, left = self.meteor
            dirty.append((int(x) - 1, int(y) - 6, 14, 9))   # trail and head here ...
            self.meteor = [x - 2.5, y + 1.2, left - 1]
            dirty.append((int(x - 2.5) - 1, int(y + 1.2) - 6, 14, 9))   # ... and one step on
            if left <= 1:
                self.meteor, self.clock = None, 0.0
                self.next_meteor = self.rng.uniform(25, 70)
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=str(Path.home() / '.local/share/workstation/theme.json'))
    parser.add_argument('--stats', type=float, default=2.0)
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text())
    fps = max(1, min(12, int(cfg.get('fps', 4))))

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
    state: dict = {'bg': None, 'sky': None, 'cell': 4, 'cols': 0, 'rows': 0, 'stats': read_stats(None),
                   'font': themes.FONT_FAMILY}

    def rebuild() -> None:
        screen = Gdk.Screen.get_default()
        w, h = screen.get_width(), screen.get_height()
        cell = themes.cell_for(w)
        cols, rows = -(-w // cell), -(-h // cell)
        win.resize(w, h)
        win.move(0, 0)
        cache = Path.home() / '.cache' / f'ws-retro-scene-v{themes.SCENE_VERSION}-{cols}x{rows}.rgb'
        try:
            rgb = cache.read_bytes()
            if len(rgb) != cols * rows * 3:
                raise OSError
        except OSError:
            rgb = themes.scene(cols, rows)
            cache.write_bytes(rgb)
        bgra = bytearray(cols * rows * 4)
        bgra[0::4], bgra[1::4], bgra[2::4], bgra[3::4] = rgb[2::3], rgb[1::3], rgb[0::3], b'\xff' * (cols * rows)
        state['bg'] = cairo.ImageSurface.create_for_data(bgra, cairo.FORMAT_RGB24, cols, rows, cols * 4)
        state['bgbuf'] = bgra
        state.update(cell=cell, cols=cols, rows=rows, sky=Sky(cols, rows))
        area.queue_draw()

    def color(cr, hexcolor: str, alpha: float = 1.0) -> None:
        r, g, b = themes.hex_rgb(hexcolor)
        cr.set_source_rgba(r / 255, g / 255, b / 255, alpha)

    def widget_rect() -> tuple[int, int, int, int]:
        w = 300
        return win.get_size()[0] - w - 28, 28, w, 150

    def draw_widget(cr) -> None:
        x, y, w, h = widget_rect()
        p = themes.PAL
        color(cr, p['deep'], 0.92)
        cr.rectangle(x, y, w, h)
        cr.fill()
        for yy in range(y + 2, y + 22):   # title bar with pinstripes like the window frames
            color(cr, p['lilac'] if yy % 2 == 0 else p['purple'])
            cr.rectangle(x + 2, yy, w - 4, 1)
            cr.fill()
        color(cr, p['grey'])
        cr.rectangle(x, y, w, 2)
        cr.rectangle(x, y, 2, h)
        cr.fill()
        color(cr, p['void'])
        cr.rectangle(x, y + h - 2, w, 2)
        cr.rectangle(x + w - 2, y, 2, h)
        cr.fill()
        font = Pango.FontDescription(f'{state["font"]} 12')
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(font)

        def text(tx: int, ty: int, s: str, col: str) -> None:
            layout.set_text(s, -1)
            color(cr, col)
            cr.move_to(tx, ty)
            PangoCairo.show_layout(cr, layout)

        st = state['stats']
        text(x + 110, y + 3, 'SYSTEM', p['cream'])

        def bar(by: int, label: str, frac: float, value: str) -> None:
            text(x + 12, by, label, p['cyan'])
            bx, bw, bh = x + 56, 150, 14
            color(cr, p['void'])
            cr.rectangle(bx, by + 1, bw, bh)
            cr.fill()
            segs = int(frac * 15 + 0.5)
            for i in range(segs):
                color(cr, p['magenta'] if i > 11 else p['cyan'] if i < 8 else p['amber'])
                cr.rectangle(bx + 2 + i * 10, by + 3, 8, bh - 4)
                cr.fill()
            text(bx + bw + 8, by, value, p['cream'])

        bar(y + 32, 'CPU', st['cpu'], f'{st["cpu"] * 100:3.0f}%')
        bar(y + 54, 'MEM', st['mem_used'] / max(1, st['mem_total']), f'{st["mem_used"] / 1024:.1f}G')
        text(x + 12, y + 80, 'NET', p['cyan'])
        text(x + 56, y + 80, f'v {human_rate(st["down"]):>6}  ^ {human_rate(st["up"]):>6}', p['cream'])
        text(x + 12, y + 102, 'UP', p['cyan'])
        text(x + 56, y + 102, uptime_text(st['uptime']), p['cream'])
        text(x + 12, y + 124, os.uname().nodename[:26], p['grey'])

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
        for sx, sy, layer, twinkle in sky.stars:
            px, py = int(sx) * cell, sy * cell
            if px + cell < clip[0] or px > clip[2] or py + cell < clip[1] or py > clip[3]:
                continue
            name = LAYERS[layer][1]
            color(cr, TWINKLE[name] if twinkle else STAR_COLORS[name])
            cr.rectangle(px, py, cell, cell)
            cr.fill()
            if layer == 2 and not twinkle:   # the near stars shine as little crosses
                color(cr, themes.PAL['ice'], 0.55)
                cr.rectangle(px - cell, py, cell, cell)
                cr.rectangle(px + cell, py, cell, cell)
                cr.rectangle(px, py - cell, cell, cell)
                cr.rectangle(px, py + cell, cell, cell)
                cr.fill()
        for mx, my, k in sky.meteor_cells():
            color(cr, themes.PAL['cream'] if k == 0 else themes.PAL['ice'], 1 - k * 0.2)
            cr.rectangle(mx * cell, my * cell, cell, cell)
            cr.fill()
        wx, wy, ww, wh = widget_rect()
        if not (wx > clip[2] or wy > clip[3] or wx + ww < clip[0] or wy + wh < clip[1]):
            draw_widget(cr)
        return False

    def tick() -> bool:
        sky, cell = state['sky'], state['cell']
        if sky is None:
            return True
        for x, y, w, h in sky.step(1.0 / fps):
            area.queue_draw_area((x - 1) * cell, (y - 1) * cell, (w + 2) * cell, (h + 2) * cell)
        return True

    def stats_tick() -> bool:
        state['stats'] = read_stats(state['stats'])
        area.queue_draw_area(*widget_rect())
        return True

    area.connect('draw', on_draw)
    Gdk.Screen.get_default().connect('size-changed', lambda *_: GLib.idle_add(rebuild))
    win.connect('destroy', Gtk.main_quit)
    rebuild()
    win.show_all()
    state['stats'] = read_stats(None)
    GLib.timeout_add(int(1000 / fps), tick)
    GLib.timeout_add(int(args.stats * 1000), stats_tick)
    Gtk.main()
    return 0


if __name__ == '__main__':
    sys.exit(main())

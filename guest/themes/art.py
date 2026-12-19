"""Pixel art of the desktop themes: icons, window borders and the wallpaper scenes (drawn from a theme manifest).

Everything here is generated from the code in this file: the pixel icons are small sprites turned into
SVG, the window borders are XPM text, the wallpaper is computed pixel by pixel. Nothing is copied from
third parties, so the work is under the licence of this repository (MIT). The only outside part is the
font Terminus (SIL Open Font License 1.1, Ubuntu package fonts-terminus), which is installed, not shipped.

This module only turns a theme into text files and numbers; provision.py decides where and as whom they
are written (system parts as root, the files of a user as that user).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import zlib

from .glyphs import GLYPHS as FONT

NAME = 'RetroSpace'
FONT_FAMILY = ''
PAL: dict[str, str] = {}
SPRITE_COLORS: dict[str, str] = {}
SPRITES: dict[str, list[str]] = {}
ICON_NAMES: dict[str, tuple] = {}


def use(manifest: dict) -> None:
    """Select the theme the functions of this module draw (its palette, sprites and names)."""
    global NAME, FONT_FAMILY, PAL, SPRITE_COLORS, SPRITES, ICON_NAMES
    NAME = ''.join(part.capitalize() for part in manifest['name'].split('-'))
    FONT_FAMILY = manifest['font']
    PAL, SPRITE_COLORS, SPRITES = manifest['palette'], manifest['sprite_colors'], manifest['sprites']
    ICON_NAMES = {k: (v[0], tuple(v[1])) for k, v in manifest['icon_names'].items()}


# --- pixel icons: 16x16 sprites -> SVG ---------------------------------------------------------------

def hex_rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def sprite_svg(rows: list[str], colors: dict[str, str] | None = None) -> str:
    """Rows of colour letters as crisp SVG rectangles (horizontal runs of one colour become one rect).

    colors: letter -> '#RRGGBB'; the sprite colours of the theme when not given."""
    table = colors or {k: PAL[v] for k, v in SPRITE_COLORS.items()}
    rects = []
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            ch = row[x]
            run = 1
            while x + run < len(row) and row[x + run] == ch:
                run += 1
            if ch in table:
                rects.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="{table[ch]}"/>')
            x += run
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" '
            'shape-rendering="crispEdges">' + ''.join(rects) + '</svg>\n')


TILE_FILLS = ('purple', 'lilac', 'magenta', 'navy', 'red', 'leaf')


def initial(name: str) -> str:
    """The letter on a generated tile: first letter or digit of the last part of an icon name."""
    last = [p for p in re.split(r'[.\-_ ]+', name) if p] or ['?']
    for ch in last[-1].upper():
        if ch in FONT:
            return ch
    return '?'


def tile_svg(name: str) -> str:
    """Icon for an app without a sprite: a tile in the theme colours with the initial in pixel letters."""
    fill = TILE_FILLS[int(hashlib.sha256(name.encode()).hexdigest(), 16) % len(TILE_FILLS)]
    grid = [['.'] * 16 for _ in range(16)]
    for y in range(1, 15):
        for x in range(1, 15):
            edge = y in (1, 14) or x in (1, 14)
            grid[y][x] = 'k' if edge else 'f'
    for x in range(2, 14):   # a light top edge, like the window frames
        grid[2][x] = 'h'
    for dy, row in enumerate(FONT[initial(name)]):
        for dx, ch in enumerate(row):
            if ch == '#':
                grid[4 + dy][5 + dx] = 'w'
                if grid[5 + dy][6 + dx] == 'f':
                    grid[5 + dy][6 + dx] = 's'   # one pixel of shadow
    colors = {'k': PAL['void'], 'f': PAL[fill], 'h': PAL['grey'], 'w': PAL['cream'], 's': PAL['void']}
    return sprite_svg([''.join(r) for r in grid], colors)


def icon_theme(extra_names=()) -> dict[str, str]:
    """Files of the icon theme, relative to /usr/share/icons/RetroSpace; everything else falls back to Papirus.

    extra_names: icon names of the users' apps; those without a sprite get a generated tile."""
    files = {'index.theme': (
        f'[Icon Theme]\nName={NAME}\nComment=Pixel icons (generated, MIT); other icons come from Papirus-Dark\n'
        'Inherits=Papirus-Dark,Adwaita,hicolor\nDirectories=scalable/apps,scalable/places,scalable/status\n\n'
        '[scalable/apps]\nContext=Applications\nSize=48\nMinSize=16\nMaxSize=512\nType=Scalable\n\n'
        '[scalable/places]\nContext=Places\nSize=48\nMinSize=16\nMaxSize=512\nType=Scalable\n\n'
        '[scalable/status]\nContext=Status\nSize=16\nMinSize=8\nMaxSize=512\nType=Scalable\n')}
    for sprite, (directory, names) in ICON_NAMES.items():
        svg = sprite_svg(SPRITES[sprite])
        for name in names:
            files[f'scalable/{directory}/{name}.svg'] = svg
    for name in sorted(set(extra_names)):
        if not any(f'/{name}.svg' in rel for rel in files):
            files[f'scalable/apps/{name}.svg'] = tile_svg(name)
    return files


# --- xfwm4 window borders (XPM) --------------------------------------------------------------------------

TITLE_H = 24
BORDER = 4


def xpm(name: str, rows: list[list[str]]) -> str:
    """rows: lists of '#RRGGBB' or None (transparent); returns an XPM file."""
    colors = sorted({c for row in rows for c in row if c})
    chars = {c: chr(ord('a') + i) for i, c in enumerate(colors)}
    chars[None] = ' '
    table = [f'" \tc None"'] + [f'"{chars[c]}\tc {c}"' for c in colors]
    lines = [''.join(chars[c] for c in row) for row in rows]
    return ('/* XPM */\nstatic char * ' + name.replace('-', '_') + '[] = {\n'
            f'"{len(rows[0])} {len(rows)} {len(colors) + 1} 1",\n' + ',\n'.join(table) + ',\n' +
            ',\n'.join(f'"{line}"' for line in lines) + '\n};\n')


def _frame_colors(active: bool) -> dict[str, str]:
    return {'hi': PAL['grey'] if active else PAL['purple'], 'face': PAL['violet'] if active else PAL['deep'],
            'lo': PAL['void'], 'stripe_a': PAL['lilac'], 'stripe_b': PAL['purple'], 'plate': PAL['lilac']}


def _title_row(y: int, active: bool) -> str:
    c = _frame_colors(active)
    if not active:
        return c['face']
    return c['stripe_a'] if y % 2 == 0 else c['stripe_b']


def title_pixmaps(active: bool) -> dict[int, list[list[str]]]:
    c = _frame_colors(active)
    out = {}
    for n in range(1, 6):
        rows = []
        for y in range(TITLE_H):
            if y == 0:
                color = c['hi']
            elif y == TITLE_H - 1:
                color = c['lo']
            elif n == 3:
                color = c['plate'] if active else c['face']  # the plate behind the title text
            else:
                color = _title_row(y, active)
            rows.append([color] * 4)
        out[n] = rows
    return out


def border_pixmaps(active: bool) -> dict[str, list[list[str]]]:
    c = _frame_colors(active)
    b, t = BORDER, TITLE_H
    side_l = [[c['hi'], c['face'], c['face'], c['lo']] for _ in range(8)]
    side_r = [[c['hi'], c['face'], c['face'], c['lo']] for _ in range(8)]
    bottom = [[c['hi']] * 8, [c['face']] * 8, [c['face']] * 8, [c['lo']] * 8]
    tl = [[c['hi']] * 6 if y == 0 else [c['hi']] + [_title_row(y, active)] * 5 for y in range(t)]
    tl[-1] = [c['lo']] * 6
    tr = [[c['hi']] * 6 if y == 0 else [_title_row(y, active)] * 5 + [c['lo']] for y in range(t)]
    tr[-1] = [c['lo']] * 6
    bl = [[c['hi'], c['face'], c['face'], c['lo'], c['lo'], c['lo'], c['lo'], c['lo']] for _ in range(b)]
    bl[-1] = [c['lo']] * 8
    br = [[c['hi']] * 4 + [c['lo']] * 4] + [[c['face']] * 4 + [c['lo']] * 4 for _ in range(b - 2)] + [[c['lo']] * 8]
    return {'left': side_l, 'right': side_r, 'bottom': bottom, 'top-left': tl, 'top-right': tr,
            'bottom-left': bl, 'bottom-right': br}


GLYPHS = {   # 7x7 button symbols
    'close': ['#.....#', '.#...#.', '..#.#..', '...#...', '..#.#..', '.#...#.', '#.....#'],
    'maximize': ['#######', '#######', '#.....#', '#.....#', '#.....#', '#.....#', '#######'],
    'maximize-toggled': ['..#####', '..#####', '#.#...#', '#.#...#', '#####.#', '#####.#', '..#####'],
    'hide': ['.......', '.......', '.......', '.......', '.......', '#######', '#######'],
    'menu': ['.......', '#######', '.......', '#######', '.......', '#######', '.......'],
    'shade': ['#######', '#######', '.......', '.......', '.......', '.......', '.......'],
    'shade-toggled': ['#######', '#######', '#.....#', '#.....#', '#.....#', '#.....#', '#######'],
    'stick': ['...#...', '..###..', '...#...', '...#...', '...#...', '...#...', '...#...'],
    'stick-toggled': ['..###..', '.#####.', '..###..', '...#...', '...#...', '...#...', '...#...'],
}
BUTTON_SIZE = 18


def button_pixmap(glyph: str, state: str, active: bool) -> list[list[str]]:
    hi, lo = PAL['grey'], PAL['void']
    face = {'prelight': PAL['lilac'], 'pressed': PAL['deep']}.get(state, PAL['violet'] if active else PAL['deep'])
    ink = PAL['cream'] if active or state != 'normal' else PAL['grey']
    if state == 'pressed':
        hi, lo = lo, hi
    rows = []
    for y in range(BUTTON_SIZE):
        row = []
        for x in range(BUTTON_SIZE):
            edge_top, edge_left = y == 0, x == 0
            edge_bottom, edge_right = y == BUTTON_SIZE - 1, x == BUTTON_SIZE - 1
            if edge_bottom or edge_right:
                row.append(lo)
            elif edge_top or edge_left:
                row.append(hi)
            else:
                row.append(face)
        rows.append(row)
    g = GLYPHS[glyph]
    ox = oy = (BUTTON_SIZE - 7) // 2 + (1 if state == 'pressed' else 0)
    for gy, line in enumerate(g):
        for gx, ch in enumerate(line):
            if ch == '#':
                rows[oy + gy][ox + gx] = ink
    return rows


def xfwm4_theme() -> dict[str, str]:
    """Files of the xfwm4 theme, relative to /usr/share/themes/RetroSpace/xfwm4."""
    files = {'themerc': (
        '# RetroSpace: Mac/Win95-like frame, generated (MIT)\n'
        f'active_text_color={PAL["cream"]}\ninactive_text_color={PAL["grey"]}\n'
        f'active_text_shadow_color={PAL["void"]}\ninactive_text_shadow_color={PAL["void"]}\n'
        'title_shadow_active=frame\ntitle_shadow_inactive=frame\n'
        'button_layout=O|HMC\nbutton_offset=4\nbutton_spacing=2\nfull_width_title=true\n'
        'title_vertical_offset_active=3\ntitle_vertical_offset_inactive=3\ntitle_horizontal_offset=0\n'
        'show_app_icon=false\nmaximized_offset=0\n')}
    for state, active in (('active', True), ('inactive', False)):
        for n, rows in title_pixmaps(active).items():
            files[f'title-{n}-{state}.xpm'] = xpm(f'title_{n}_{state}', rows)
        for part, rows in border_pixmaps(active).items():
            files[f'{part}-{state}.xpm'] = xpm(f'{part}_{state}', rows)
        for glyph in GLYPHS:
            for bstate in ('normal', 'prelight', 'pressed'):
                if state == 'inactive' and bstate != 'normal':
                    continue
                suffix = state if bstate == 'normal' else bstate
                files[f'{glyph}-{suffix}.xpm'] = xpm(f'{glyph}_{suffix}', button_pixmap(glyph, bstate, active))
    return files


# --- the scene: pixel art in a small grid, scaled up by whole numbers -----------------------------------------

SCENE_VERSION = 3   # part of the cache file names: bump when scene() changes
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def _hash(x: int, y: int, seed: int) -> float:
    n = (x * 374761393 + y * 668265263 + seed * 144665) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def _noise(x: float, y: float, seed: int) -> float:
    x0, y0 = math.floor(x), math.floor(y)
    fx, fy = x - x0, y - y0
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a, b = _hash(x0, y0, seed), _hash(x0 + 1, y0, seed)
    c, d = _hash(x0, y0 + 1, seed), _hash(x0 + 1, y0 + 1, seed)
    return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy


def _fbm(x: float, y: float, seed: int) -> float:
    return 0.6 * _noise(x / 22, y / 22, seed) + 0.3 * _noise(x / 9, y / 9, seed + 1) + 0.1 * _noise(x / 4, y / 4, seed + 2)


PLANET = [hex_rgb(c) for c in ('#5B2A86', '#B2477E', '#E8864F', '#FFC857')]   # night side to lit side


def cell_for(width: int) -> int:
    """Pixel-art cell size in screen pixels so that the picture has about 480 cells across."""
    return max(2, width // 480)


def scene(width: int, height: int, seed: int = 7) -> bytes:
    """The backdrop in a width x height grid as packed RGB bytes (nebula, planet with ring, moon, fixed stars)."""
    pcx, pcy, pr = width * 0.74, height * 0.64, height * 0.20
    mcx, mcy, mr = width * 0.17, height * 0.24, height * 0.055
    tilt = math.radians(-18)
    ct, st = math.cos(tilt), math.sin(tilt)
    SKY = [hex_rgb(PAL[k]) for k in ('void', 'deep', 'violet', 'purple')]
    out = bytearray(width * height * 3)
    i = 0
    for y in range(height):
        for x in range(width):
            bay = BAYER[y & 3][x & 3] / 16.0
            t = (y / height) ** 1.8 * 1.2
            level = min(len(SKY) - 1, int(t * (len(SKY) - 1) + bay))
            rgb = SKY[max(0, level)]
            neb = _fbm(x, y, seed)
            if neb + bay * 0.10 > 0.70:
                rgb = hex_rgb('#8C2F86' if neb > 0.76 + bay * 0.04 else '#4A2278')
            elif _fbm(x + 400, y + 90, seed + 9) + bay * 0.08 > 0.69:
                rgb = hex_rgb('#1F2B66')
            if _hash(x, y, seed + 3) > 0.9965:
                rgb = hex_rgb(PAL['cream'] if _hash(y, x, seed) > 0.4 else PAL['ice'])
            # ring (behind part first), planet, ring (front part)
            dx, dy = x - pcx, y - pcy
            rx, ry = dx * ct + dy * st, -dx * st + dy * ct
            ring = 1.55 * pr > math.hypot(rx, ry * 3.4) > 1.25 * pr
            dist = math.hypot(dx, dy)
            if ring and ry < 0 and dist > pr:
                rgb = hex_rgb('#C9A8E8') if (int(math.hypot(rx, ry * 3.4)) // 3) % 3 else hex_rgb('#8D6BC2')
            if dist < pr:
                lit = 0.5 - (dx * 0.6 + dy * 0.8) / (2 * pr) * 0.9 + 0.12 * math.sin(dy / pr * 9)
                rgb = PLANET[max(0, min(3, int(lit * 3.6 + bay - 0.2)))]
            if ring and ry >= 0:
                rgb = hex_rgb('#C9A8E8') if (int(math.hypot(rx, ry * 3.4)) // 3) % 3 else hex_rgb('#8D6BC2')
            md = math.hypot(x - mcx, y - mcy)
            if md < mr:
                crater = any(math.hypot(x - mcx - ox * mr, y - mcy - oy * mr) < rr * mr for ox, oy, rr in
                             ((-0.35, -0.3, 0.22), (0.25, 0.35, 0.16), (-0.2, 0.45, 0.1)))
                rgb = hex_rgb('#8D86B8' if crater else (PAL['cream'] if (x - mcx) + (y - mcy) < mr * 0.3 else PAL['ice']))
            out[i:i + 3] = bytes(rgb)
            i += 3
    return bytes(out)


def png(width: int, height: int, rgb: bytes, scale: int = 1) -> bytes:
    """A PNG of the RGB grid, every cell blown up to scale x scale pixels (nearest neighbour)."""
    rows = []
    for y in range(height):
        row = rgb[y * width * 3:(y + 1) * width * 3]
        big = b''.join(row[x * 3:x * 3 + 3] * scale for x in range(width)) if scale > 1 else row
        rows.extend([b'\0' + big] * scale)
    raw = b''.join(rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width * scale, height * scale, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


# --- scene "city": night skyline under a ringed planet, with the actors that move on it -----------------------

def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def scene_city(width: int, height: int, seed: int = 7) -> tuple[bytes, dict]:
    """Returns the still backdrop (RGB bytes) and the actors: blinking windows, beacons, the rail row, star rows."""
    import random
    rng = random.Random(seed)
    pal = {k: hex_rgb(v) for k, v in PAL.items()}
    px = [[(0, 0, 0)] * width for _ in range(height)]
    horizon = int(height * 0.80)
    ramp = [pal['void'], pal['deep'], pal['violet'], hex_rgb('#4A2A8A'), hex_rgb('#8C2F86'), hex_rgb('#E8864F')]
    for y in range(height):
        t = min(1.0, (y / horizon) ** 2.2) * (len(ramp) - 1)
        for x in range(width):
            level = min(len(ramp) - 1, int(t + BAYER[y & 3][x & 3] / 16.0))
            px[y][x] = ramp[level]
    for _ in range(width * height // 420):   # fixed stars, only in the upper sky
        x, y = rng.randrange(width), rng.randrange(int(height * 0.55))
        px[y][x] = pal['cream'] if rng.random() < 0.5 else pal['grey']
    # ringed planet and moon
    pcx, pcy, pr = width * 0.24, height * 0.30, height * 0.17
    tilt = math.radians(-20)
    ct, st = math.cos(tilt), math.sin(tilt)
    ring = [hex_rgb('#C9A8E8'), hex_rgb('#8D6BC2')]
    for y in range(max(0, int(pcy - pr * 2)), min(horizon, int(pcy + pr * 2))):
        for x in range(max(0, int(pcx - pr * 2)), min(width, int(pcx + pr * 2))):
            dx, dy = x - pcx, y - pcy
            rx, ry = dx * ct + dy * st, -dx * st + dy * ct
            d = math.hypot(rx, ry * 3.4)
            on_ring = 1.25 * pr < d < 1.6 * pr
            dist = math.hypot(dx, dy)
            color = None
            if on_ring and ry < 0 and dist > pr:
                color = ring[(int(d) // 3) % 2]
            if dist < pr:
                lit = 0.5 - (dx * 0.6 + dy * 0.8) / (2 * pr) * 0.9 + 0.1 * math.sin(dy / pr * 9)
                color = PLANET[max(0, min(3, int(lit * 3.6 + BAYER[y & 3][x & 3] / 16.0 - 0.2)))]
            if on_ring and ry >= 0:
                color = ring[(int(d) // 3) % 2]
            if color:
                px[y][x] = color
    mcx, mcy, mr = width * 0.60, height * 0.13, height * 0.05
    for y in range(int(mcy - mr) - 1, int(mcy + mr) + 2):
        for x in range(int(mcx - mr) - 1, int(mcx + mr) + 2):
            if math.hypot(x - mcx, y - mcy) < mr:
                crater = any(math.hypot(x - mcx - ox * mr, y - mcy - oy * mr) < rr * mr
                             for ox, oy, rr in ((-0.35, -0.3, 0.22), (0.25, 0.35, 0.16), (-0.2, 0.45, 0.1)))
                px[y][x] = pal['grey'] if crater else (pal['cream'] if (x - mcx) + (y - mcy) < mr * 0.3 else pal['ice'])
    actors: dict = {'windows': [], 'beacons': [], 'star_rows': int(height * 0.55), 'rail_y': 0, 'horizon': horizon}

    def skyline(base: int, colour: tuple, lit_p: float, h_lo: float, h_hi: float, wmin: int, wmax: int, blink: bool) -> None:
        x = -rng.randrange(wmax)
        tallest = (0, 0, 0)
        while x < width:
            bw = rng.randint(wmin, wmax)
            bh = int(height * rng.uniform(h_lo, h_hi))
            top = base - bh
            for yy in range(max(0, top), base):
                for xx in range(max(0, x), min(width, x + bw)):
                    px[yy][xx] = colour
            if lit_p:
                for wy in range(top + 3, base - 2, 3):
                    for wx in range(x + 2, x + bw - 2, 3):
                        if 0 <= wx < width and rng.random() < lit_p:
                            lit = (pal['amber'], pal['amber'], pal['ice'], pal['orange'])[rng.randrange(4)]
                            px[wy][wx] = lit
                            if blink and rng.random() < 0.25:
                                actors['windows'].append((wx, wy, lit, colour))
            if bh > tallest[0]:
                tallest = (bh, x + bw // 2, top)
            x += bw
        if blink:
            for _ in range(3):
                bx = rng.randrange(width)
                for yy in range(base - 1, 0, -1):   # a beacon on the highest roof at this column
                    if px[yy][bx] != px[yy - 1][bx] and px[yy - 1][bx] not in (colour,):
                        actors['beacons'].append((bx, yy))
                        break

    skyline(horizon + 4, _mix(pal['violet'], pal['void'], 0.45), 0.0, 0.10, 0.26, 8, 16, False)
    skyline(int(height * 0.93), _mix(pal['void'], pal['deep'], 0.3), 0.38, 0.12, 0.34, 9, 20, True)
    rail = int(height * 0.945)
    for x in range(width):   # rail and ground
        for y in range(int(height * 0.93), height):
            px[y][x] = pal['void']
        px[rail][x] = pal['grey'] if x % 7 else pal['purple']
        px[min(height - 1, rail + 2)][x] = pal['deep']
    actors['rail_y'] = rail
    out = bytearray()
    for row in px:
        for c in row:
            out += bytes(c)
    return bytes(out), actors


SCENES = ('city', 'space')


def render_scene(name: str, width: int, height: int) -> tuple[bytes, dict]:
    """The still backdrop and the actors of a scene by name."""
    if name == 'city':
        return scene_city(width, height)
    if name == 'space':
        return scene(width, height), {'windows': [], 'beacons': [], 'star_rows': height, 'rail_y': 0, 'horizon': height}
    raise ValueError(f'unknown scene {name}')

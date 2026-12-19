"""Desktop themes: complete looks that a user can choose in the config (`users[].theme`).

Only "retro-space" so far: pixel art, retro Mac/Win95 window borders, a bitmap font, a rofi launcher
with hard edges and a starfield desktop that may animate (see retro_desktop.py).

Everything here is generated from the code in this file: the pixel icons are small sprites turned into
SVG, the window borders are XPM text, the wallpaper is computed pixel by pixel. Nothing is copied from
third parties, so the work is under the licence of this repository (MIT). The only outside part is the
font Terminus (SIL Open Font License 1.1, Ubuntu package fonts-terminus), which is installed, not shipped.

This module only turns a theme into text files and numbers; provision.py decides where and as whom they
are written (system parts as root, the files of a user as that user).
"""
from __future__ import annotations

import json
import math
import struct
import zlib

THEMES = ('retro-space',)
NAME = 'RetroSpace'                      # xfwm4 theme and icon theme directory name
FONT_FAMILY = 'Terminus (TTF)'           # family name of the Ubuntu package fonts-terminus
APT = ('fonts-terminus', 'papirus-icon-theme', 'rofi', 'xfce4-whiskermenu-plugin', 'librsvg2-common',
       'python3-gi', 'python3-gi-cairo', 'gir1.2-gtk-3.0')

PAL = {
    'void': '#0B0A1E', 'deep': '#17103A', 'violet': '#2A2260', 'purple': '#5A38A8', 'lilac': '#7A4CD6',
    'grey': '#8D86B8', 'cream': '#F4ECD8', 'magenta': '#D03FA0', 'cyan': '#3AD0E0', 'ice': '#9BE7EF',
    'amber': '#FFC857', 'orange': '#FF8A3D', 'red': '#E5484D', 'navy': '#2C3A7A',
}


def hex_rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


# --- pixel icons: 16x16 sprites -> SVG ---------------------------------------------------------------

SPRITE_COLORS = {'k': 'void', 'w': 'cream', 'g': 'grey', 'p': 'purple', 'l': 'lilac', 'm': 'magenta', 'c': 'cyan',
                 'i': 'ice', 'y': 'amber', 'o': 'orange', 'd': 'violet', 'r': 'red', 'n': 'navy', 'e': 'deep'}

SPRITES = {
    'terminal': [
        'kkkkkkkkkkkkkkkk', 'kmmmmmmmmmmmmmmk', 'kmwmwmwmmmmmmmmk', 'kkkkkkkkkkkkkkkk',
        'keeeeeeeeeeeeeek', 'keceeeeeeeeeeeek', 'keiceeeeeeeeeeek', 'keeiceeeeeeeeeek',
        'keeiceeeeeeeeeek', 'keiceeeeeeeeeeek', 'keceeeyyyyeeeeek', 'keeeeeeeeeeeeeek',
        'keeeeeeeeeeeeeek', 'keeeeeeeeeeeeeek', 'kkkkkkkkkkkkkkkk', '................'],
    'folder': [
        '................', '................', '.kkkkkk.........', 'kyyyyyyk........',
        'kyoooooykkkkkkk.', 'kyoooooyyyyyyyyk', 'kyoooooooooooook', 'kyooyyyyyyyyyook',
        'kyoyyyyyyyyyyyok', 'kyoyyyyyyyyyyyok', 'kyoyyyyyyyyyyyok', 'kyoooooooooooook',
        'kyyyyyyyyyyyyyyk', 'kkkkkkkkkkkkkkkk', '................', '................'],
    'home': [
        '................', '.......kk.......', '......kmmk......', '.....kmmmmk.....',
        '....kmmmmmmk....', '...kmmmmmmmmk...', '..kmmmmmmmmmmk..', '.kkkkkkkkkkkkkk.',
        '..kwwwwwwwwwwk..', '..kwwwkkkkwwwk..', '..kwwwkyykwwwk..', '..kwwwkykkwwwk..',
        '..kwwwkyykwwwk..', '..kwwwkyykwwwk..', '..kkkkkkkkkkkk..', '................'],
    'globe': [
        '................', '.....kkkkkk.....', '...kkcccciikk...', '..kccciccciiick.',
        '.kcccciccciiickk', '.kcnnciccciiiick', 'kccnnnccciccicck', 'kcccnnccicccccck',
        'kcciccccccnnncck', 'kcciicccccnnnick', '.kcciiccccnnick.', '.kccciicccnncck.',
        '..kcccciiccckk..', '...kkccccckk....', '.....kkkkkk.....', '................'],
    'gear': [
        '................', '.......kk.......', '....kk.gg.kk....', '...kgg.gg.ggk...',
        '....kggggggk....', '..kgggkkkkgggk..', '.kgg.kppppk.ggk.', '.kggkkpggpkkggk.',
        '.kggkkpggpkkggk.', '.kgg.kppppk.ggk.', '..kgggkkkkgggk..', '....kggggggk....',
        '...kgg.gg.ggk...', '....kk.gg.kk....', '.......kk.......', '................'],
    'note': [
        '................', '..kkkkkkkkkkk...', '..kwwwwwwwwwkk..', '..kwkkkkkkwwwkk.',
        '..kwwwwwwwwwwwk.', '..kwkkkkkkkkwwk.', '..kwwwwwwwwwwwk.', '..kwkkkkkkkwwwk.',
        '..kwwwwwwwwwwwk.', '..kwkkkkkwwwwwk.', '..kwwwwwwwwwwwk.', '..kwwwwwwwwwwwk.',
        '..kwwwwwwwwwwwk.', '..kkkkkkkkkkkkk.', '................', '................'],
    'search': [
        '................', '....kkkkkk......', '...kiiiiiik.....', '..kiccccccik....', '..kicccccccik...',
        '..kicccccccik...', '..kicccccccik...', '..kiccccccik....', '...kiiiiiikk....', '....kkkkkk.koyk.',
        '.........koyk...', '..........koyk..', '...........koyk.', '............koyk', '................', '................'],
    'desktop': [
        '................', '.kkkkkkkkkkkkkk.', '.kggggggggggggk.', '.kgeeeeeeeeeegk.', '.kgeeeecccceegk.',
        '.kgeeccciceeegk.', '.kgeeeeccceeegk.', '.kgeeeeeeeeeegk.', '.kgeeeeeeeeeegk.', '.kggggggggggggk.',
        '.kkkkkkkkkkkkkk.', '.......kk.......', '.....kkggkk.....', '....kggggggk....', '....kkkkkkkk....', '................'],
    'trash': [
        '................', '.....kkkkkk.....', '..kkkkgggkkkk...', '..kggggggggggk..',
        '...kkkkkkkkkk...', '...kgkgkgkgkgk..', '...kgkgkgkgkgk..', '...kgkgkgkgkgk..',
        '...kgkgkgkgkgk..', '...kgkgkgkgkgk..', '...kgkgkgkgkgk..', '...kgkgkgkgkgk..',
        '...kgggggggggk..', '....kkkkkkkkk...', '................', '................'],
}

# freedesktop icon names that show a sprite, per icon theme directory
ICON_NAMES = {
    'terminal': ('apps', ('utilities-terminal', 'org.xfce.terminal', 'org.xfce.terminalemulator', 'xfce-terminal',
                          'terminal')),
    'folder': ('places', ('folder', 'inode-directory', 'system-file-manager', 'org.xfce.thunar', 'thunar',
                          'org.xfce.filemanager')),
    'search': ('apps', ('org.xfce.appfinder', 'xfce4-appfinder', 'system-search', 'edit-find')),
    'desktop': ('places', ('user-desktop', 'preferences-desktop-display', 'video-display', 'org.xfce.showdesktop')),
    'home': ('places', ('user-home', 'folder-home')),
    'globe': ('apps', ('web-browser', 'internet-web-browser', 'google-chrome', 'chromium', 'org.mozilla.firefox',
                       'firefox', 'applications-internet', 'org.xfce.webbrowser')),
    'gear': ('apps', ('preferences-system', 'org.xfce.settings.manager', 'xfce4-settings-manager',
                      'applications-system', 'org.xfce.settings.appearance')),
    'note': ('apps', ('accessories-text-editor', 'text-editor', 'org.xfce.mousepad', 'mousepad', 'text-x-generic')),
    'trash': ('places', ('user-trash', 'user-trash-full', 'edittrash')),
}


def sprite_svg(rows: list[str]) -> str:
    """Rows of colour letters as crisp SVG rectangles (horizontal runs of one colour become one rect)."""
    rects = []
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            ch = row[x]
            run = 1
            while x + run < len(row) and row[x + run] == ch:
                run += 1
            if ch in SPRITE_COLORS:
                rects.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="{PAL[SPRITE_COLORS[ch]]}"/>')
            x += run
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" '
            'shape-rendering="crispEdges">' + ''.join(rects) + '</svg>\n')


def icon_theme() -> dict[str, str]:
    """Files of the icon theme, relative to /usr/share/icons/RetroSpace; everything else falls back to Papirus."""
    files = {'index.theme': (
        f'[Icon Theme]\nName={NAME}\nComment=Pixel icons (generated, MIT); other icons come from Papirus-Dark\n'
        'Inherits=Papirus-Dark,Adwaita,hicolor\nDirectories=scalable/apps,scalable/places\n\n'
        '[scalable/apps]\nContext=Applications\nSize=48\nMinSize=16\nMaxSize=512\nType=Scalable\n\n'
        '[scalable/places]\nContext=Places\nSize=48\nMinSize=16\nMaxSize=512\nType=Scalable\n')}
    for sprite, (directory, names) in ICON_NAMES.items():
        svg = sprite_svg(SPRITES[sprite])
        for name in names:
            files[f'scalable/{directory}/{name}.svg'] = svg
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


# --- GTK, panel, rofi, terminal ----------------------------------------------------------------------------

def gtk_css() -> str:
    p = PAL
    return f'''/* workstation theme retro-space (generated) */
@define-color theme_selected_bg_color {p['lilac']};
@define-color theme_selected_fg_color {p['cream']};
@define-color theme_bg_color {p['violet']};
@define-color theme_base_color {p['deep']};
@define-color theme_fg_color {p['cream']};
@define-color theme_text_color {p['cream']};
@define-color accent_bg_color {p['lilac']};
@define-color accent_color {p['cyan']};
* {{ border-radius: 0; font-family: "{FONT_FAMILY}", monospace; text-shadow: none; box-shadow: none; }}
window, .background, dialog {{ background-color: {p['violet']}; color: {p['cream']}; }}
button, entry, spinbutton, combobox button {{
  border: 2px solid; border-color: {p['grey']} {p['void']} {p['void']} {p['grey']};
  background-image: none; background-color: {p['violet']}; color: {p['cream']}; padding: 2px 8px; }}
button:hover {{ background-color: {p['purple']}; }}
button:active, button:checked {{ border-color: {p['void']} {p['grey']} {p['grey']} {p['void']}; background-color: {p['deep']}; }}
entry {{ background-color: {p['deep']}; border-color: {p['void']} {p['grey']} {p['grey']} {p['void']}; }}
selection, *:selected {{ background-color: {p['lilac']}; color: {p['cream']}; }}
menu, .menu, .popup, tooltip, popover {{ background-color: {p['deep']}; border: 2px solid {p['grey']}; color: {p['cream']}; }}
menuitem:hover {{ background-color: {p['lilac']}; }}
scrollbar slider {{ background-color: {p['purple']}; border: 2px solid {p['void']}; min-width: 12px; min-height: 12px; }}
scrollbar trough {{ background-color: {p['deep']}; }}
#XfcePanelWindow, .xfce4-panel {{ background-color: {p['deep']}; background-image: none;
  border-top: 2px solid {p['grey']}; color: {p['cream']}; }}
.xfce4-panel button {{ border: 2px solid transparent; background: transparent; padding: 0 3px; }}
.xfce4-panel button:hover {{ border-color: {p['grey']} {p['void']} {p['void']} {p['grey']}; background-color: {p['violet']}; }}
'''


def rofi_theme() -> str:
    p = PAL
    return ('* {\n'
            f'  bg: {p["deep"]}; fg: {p["cream"]}; accent: {p["lilac"]}; edge: {p["grey"]}; dark: {p["void"]};\n'
            f'  background-color: transparent; text-color: @fg; font: "{FONT_FAMILY} 14";\n}}\n'
            'window { background-color: @bg; border: 3px; border-color: @edge; border-radius: 0; width: 34%; padding: 0; }\n'
            'mainbox { padding: 10px; border: 2px; border-color: @dark; }\n'
            'inputbar { padding: 6px 8px; background-color: @dark; children: [prompt, entry]; spacing: 8px; }\n'
            f'prompt {{ text-color: {p["cyan"]}; }}\n'
            'listview { lines: 9; margin: 8px 0 0 0; spacing: 2px; scrollbar: false; }\n'
            'element { padding: 4px 8px; }\n'
            'element selected { background-color: @accent; text-color: @fg; }\n'
            'element-icon { size: 24px; margin: 0 8px 0 0; }\n')


def terminalrc() -> str:
    p = PAL
    palette = [p['void'], p['red'], '#6BD18A', p['amber'], p['lilac'], p['magenta'], p['cyan'], p['cream'],
               p['deep'], p['orange'], '#9CF0B3', '#FFE08A', '#A98BFF', '#F27AC8', p['ice'], '#FFFFFF']
    return ('[Configuration]\n'
            f'ColorForeground={p["cream"]}\nColorBackground={p["void"]}\nColorCursor={p["cyan"]}\n'
            f'ColorBold={p["amber"]}\nColorBoldUseDefault=FALSE\nColorPalette={";".join(palette)}\n'
            f'FontName={FONT_FAMILY} 14\nMiscMenubarDefault=FALSE\nMiscBordersDefault=TRUE\nScrollingBar=TERMINAL_SCROLLBAR_NONE\n'
            'BackgroundMode=TERMINAL_BACKGROUND_SOLID\nMiscCursorShape=TERMINAL_CURSOR_SHAPE_BLOCK\n')


def session_settings(animated: bool, font: str) -> dict:
    """What ws-theme-session sets in a running Xfce session (xfconf) and which wallpaper mode it uses."""
    return {
        'theme': 'retro-space', 'animated': animated, 'fps': 4,
        'xsettings': {'/Net/ThemeName': 'Adwaita-dark', '/Net/IconThemeName': NAME,
                      '/Gtk/FontName': f'{font} 12', '/Gtk/MonospaceFontName': f'{font} 12',
                      '/Xft/Antialias': 0, '/Xft/HintStyle': 'hintfull'},
        'xfwm4': {'/general/theme': NAME, '/general/title_font': f'{font} Bold 12', '/general/use_compositing': True,
                  '/general/show_frame_shadow': False, '/general/show_popup_shadow': False,
                  '/general/title_alignment': 'center', '/general/button_layout': 'O|HMC'},
        'launcher': 'rofi -show drun -theme ~/.config/rofi/retro-space.rasi',
    }


def user_files(user: str, animated: bool) -> dict[str, str]:
    home = f'/home/{user}'
    return {
        f'{home}/.local/share/workstation/theme.json': json.dumps(session_settings(animated, FONT_FAMILY), sort_keys=True) + '\n',
        f'{home}/.config/gtk-3.0/gtk.css': gtk_css(),
        f'{home}/.config/xfce4/terminal/terminalrc': terminalrc(),
        f'{home}/.config/rofi/retro-space.rasi': rofi_theme(),
        f'{home}/.config/autostart/workstation-theme.desktop':
            '[Desktop Entry]\nType=Application\nName=Workstation theme\nExec=/usr/local/bin/ws-theme-session\n'
            'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n',
    }


def system_files() -> dict[str, str]:
    """Files every themed desktop needs, as absolute paths (written as root)."""
    out = {f'/usr/share/icons/{NAME}/{rel}': text for rel, text in icon_theme().items()}
    out.update({f'/usr/share/themes/{NAME}/xfwm4/{rel}': text for rel, text in xfwm4_theme().items()})
    return out


# --- the scene: pixel art in a small grid, scaled up by whole numbers -----------------------------------------

SCENE_VERSION = 2   # part of the cache file names: bump when scene() changes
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


SKY = [hex_rgb(PAL[k]) for k in ('void', 'deep', 'violet', 'purple')]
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

"""The mood: one small document that sets the look of the desktop and the TV.

Document (version 1): id, labels, colors {background, primary, accent, highlight,
foreground} as #RRGGBB, motion {intensity 0..100}, revision. The palette of the owner
is in moods.json. This module validates a document and turns it into files; it never
runs anything itself, so provision.py decides where and as whom they are written.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
ID_RE = re.compile(r'^[a-z][a-z0-9_]{0,40}$')
ROLES = ('background', 'primary', 'accent', 'highlight', 'foreground')
MOOD_FILE = '/etc/workstation/mood.json'


class Invalid(ValueError):
    pass


def palette() -> dict:
    return json.loads((HERE / 'moods.json').read_text(encoding='utf-8'))


def from_palette(mood_id: str, revision: int = 1) -> dict:
    entry = palette()['moods'].get(mood_id)
    if entry is None:
        raise Invalid(f'unknown mood {mood_id}')
    return {'version': 1, 'id': mood_id, 'labels': entry['labels'], 'colors': dict(entry['colors']),
            'motion': dict(entry['motion']), 'revision': revision}


def validate(doc: dict) -> dict:
    if not isinstance(doc, dict) or doc.get('version', 1) != 1:
        raise Invalid('mood: expected a version 1 document')
    if not isinstance(doc.get('id'), str) or not ID_RE.fullmatch(doc['id']):
        raise Invalid('mood: bad id')
    colors = doc.get('colors')
    if not isinstance(colors, dict) or set(colors) != set(ROLES) or not all(
            isinstance(colors[r], str) and COLOR_RE.fullmatch(colors[r]) for r in ROLES):
        raise Invalid('mood: colors must be the five roles as #RRGGBB')
    intensity = (doc.get('motion') or {}).get('intensity', 30)
    if isinstance(intensity, bool) or not isinstance(intensity, int) or not 0 <= intensity <= 100:
        raise Invalid('mood: motion.intensity must be 0..100')
    labels = doc.get('labels') or {}
    if not isinstance(labels, dict) or not all(isinstance(v, str) and len(v) <= 60 and '<' not in v for v in labels.values()):
        raise Invalid('mood: bad labels')
    revision = doc.get('revision', 1)
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise Invalid('mood: bad revision')
    return {'version': 1, 'id': doc['id'], 'labels': {k: v for k, v in labels.items() if k in ('en', 'de')},
            'colors': {r: colors[r].upper() for r in ROLES}, 'motion': {'intensity': intensity}, 'revision': revision}


def rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def mix(a: str, b: str, t: float) -> str:
    ra, rb = rgb(a), rgb(b)
    return '#' + ''.join(f'{round(x + (y - x) * t):02X}' for x, y in zip(ra, rb))


def wallpaper_svg(doc: dict, width: int = 3840, height: int = 2160) -> str:
    """A calm, generated wallpaper in the mood's colours: depth gradient, two glows, rings."""
    c = doc['colors']
    deep = mix(c['background'], '#000000', 0.45)
    rings = 3 + doc['motion']['intensity'] // 15
    cx, cy = int(width * 0.68), int(height * 0.42)
    ring_svg = ''.join(
        f'<circle cx="{cx}" cy="{cy}" r="{int(height * (0.16 + i * 0.075))}" fill="none" stroke="{c["accent"]}" '
        f'stroke-opacity="{max(0.04, 0.22 - i * 0.025):.3f}" stroke-width="{max(2, 6 - i)}"/>' for i in range(rings))
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<defs>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c['background']}"/><stop offset="1" stop-color="{deep}"/></linearGradient>
<radialGradient id="g1" cx="{cx / width:.3f}" cy="{cy / height:.3f}" r="0.55"><stop offset="0" stop-color="{c['primary']}" stop-opacity="0.55"/><stop offset="1" stop-color="{c['primary']}" stop-opacity="0"/></radialGradient>
<radialGradient id="g2" cx="0.12" cy="0.92" r="0.6"><stop offset="0" stop-color="{c['accent']}" stop-opacity="0.30"/><stop offset="1" stop-color="{c['accent']}" stop-opacity="0"/></radialGradient>
</defs>
<rect width="{width}" height="{height}" fill="url(#bg)"/>
<rect width="{width}" height="{height}" fill="url(#g1)"/>
<rect width="{width}" height="{height}" fill="url(#g2)"/>
{ring_svg}
<circle cx="{cx}" cy="{cy}" r="{int(height * 0.05)}" fill="{c['highlight']}" fill-opacity="0.85"/>
</svg>
'''


def terminal_colors(doc: dict) -> list[str]:
    c = doc['colors']
    base = [c['background'], '#E06C75', '#98C379', c['highlight'], c['primary'], '#C678DD', c['accent'], c['foreground']]
    return base + [mix(x, '#FFFFFF', 0.18) for x in base]


def gtk_css(doc: dict) -> str:
    c = doc['colors']
    return (f'/* workstation mood {doc["id"]} (generated; changed by the mood) */\n'
            f'@define-color theme_selected_bg_color {c["primary"]};\n'
            f'@define-color accent_bg_color {c["primary"]};\n'
            f'@define-color accent_color {c["accent"]};\n'
            f'@define-color theme_bg_color {mix(c["background"], "#FFFFFF", 0.06)};\n'
            f'@define-color theme_base_color {c["background"]};\n'
            f'@define-color theme_fg_color {c["foreground"]};\n'
            f'@define-color theme_text_color {c["foreground"]};\n'
            f'@define-color theme_selected_fg_color {c["background"]};\n'
            '/* desktop icon labels stay readable on the generated wallpaper */\n'
            'XfdesktopIconView.view, .xfdesktop-icon-view.view {\n'
            f'  color: {c["foreground"]}; background-color: transparent; text-shadow: 0 1px 3px rgba(0,0,0,0.85); }}\n'
            'XfdesktopIconView.view:selected, .xfdesktop-icon-view.view:selected {\n'
            f'  color: {c["foreground"]}; background-color: alpha({c["primary"]}, 0.35); border-radius: 6px; }}\n')


def terminalrc(doc: dict) -> str:
    c = doc['colors']
    return ('[Configuration]\n'
            f'ColorForeground={c["foreground"]}\nColorBackground={c["background"]}\nColorCursor={c["accent"]}\n'
            f'ColorBold={c["highlight"]}\nColorBoldUseDefault=FALSE\nColorPalette={";".join(terminal_colors(doc))}\n'
            'FontName=JetBrains Mono 11\nMiscMenubarDefault=FALSE\nMiscBordersDefault=FALSE\nScrollingBar=TERMINAL_SCROLLBAR_NONE\n'
            'BackgroundMode=TERMINAL_BACKGROUND_TRANSPARENT\nBackgroundDarkness=0.88\nMiscCursorShape=TERMINAL_CURSOR_SHAPE_IBEAM\n')


def rofi_theme(doc: dict) -> str:
    c = doc['colors']
    return ('* {\n'
            f'  bg: {c["background"]}F0; fg: {c["foreground"]}; accent: {c["primary"]}; hl: {c["highlight"]};\n'
            '  background-color: transparent; text-color: @fg; font: "Inter 13";\n}\n'
            'window { background-color: @bg; border: 2px; border-color: @accent; border-radius: 14px; width: 38%; padding: 18px; }\n'
            'inputbar { padding: 10px 14px; border-radius: 10px; background-color: #ffffff12; children: [prompt, entry]; spacing: 10px; }\n'
            'prompt { text-color: @accent; }\n'
            'listview { lines: 8; margin: 12px 0 0 0; spacing: 4px; }\n'
            'element { padding: 8px 12px; border-radius: 10px; }\n'
            'element selected { background-color: @accent; text-color: @bg; }\n'
            'element-icon { size: 28px; margin: 0 10px 0 0; }\n')


def rice_settings(doc: dict, wallpaper: str) -> dict:
    """What ws-rice-session sets in a running Xfce session (xfconf), as plain data."""
    c = doc['colors']
    r, g, b = rgb(c['background'])
    return {
        'wallpaper': wallpaper,
        'xsettings': {'/Net/ThemeName': 'Adwaita-dark', '/Net/IconThemeName': 'Papirus-Dark',
                      '/Gtk/FontName': 'Inter 10', '/Gtk/MonospaceFontName': 'JetBrains Mono 10'},
        'xfwm4': {'/general/title_font': 'Inter Bold 10', '/general/use_compositing': True,
                  '/general/show_frame_shadow': True, '/general/title_alignment': 'center'},
        'panel_rgba': [round(r / 255, 4), round(g / 255, 4), round(b / 255, 4), 0.86],
        'launcher': 'rofi -show drun -theme ~/.config/rofi/mood.rasi',
    }


def user_files(doc: dict, user: str) -> dict[str, str]:
    """Files in the user's home that carry the mood (all regenerated on every change)."""
    home = f'/home/{user}'
    # named by mood: Xfce reloads a wallpaper only when its path changes
    wallpaper = f'{home}/.local/share/workstation/wallpaper-{doc["id"]}.svg'
    return {
        wallpaper: wallpaper_svg(doc),
        f'{home}/.local/share/workstation/rice.json': json.dumps(rice_settings(doc, wallpaper), sort_keys=True) + '\n',
        f'{home}/.config/gtk-3.0/gtk.css': gtk_css(doc),
        f'{home}/.config/xfce4/terminal/terminalrc': terminalrc(doc),
        f'{home}/.config/rofi/mood.rasi': rofi_theme(doc),
        f'{home}/.config/autostart/workstation-rice.desktop':
            '[Desktop Entry]\nType=Application\nName=Workstation mood\nExec=/usr/local/bin/ws-rice-session\n'
            'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n',
    }

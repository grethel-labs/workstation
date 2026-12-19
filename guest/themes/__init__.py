"""Desktop themes: a theme is a directory here (`<name>/theme.json`: palette, font, sprites, scenes, widgets, logo).

A user's `desktop` block of the config picks a theme and switches its parts on or off (wallpaper, widgets,
greeting, dock, system styles). `resolve` validates the block and fills the defaults; `user_files` and
`system_files` turn it into text files. Nothing here writes or runs anything: provision.py decides where and
as whom files are written and keeps the list of what it wrote, so switching a theme off removes exactly that.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import art, style

THEMES_DIR = Path(__file__).resolve().parent
_CACHE: dict[str, dict] = {}
KEYS = ('theme', 'wallpaper', 'widgets', 'greeting', 'dock', 'system_theme', 'editor')


class Invalid(ValueError):
    pass


def available() -> list[str]:
    return sorted(p.parent.name for p in THEMES_DIR.glob('*/theme.json'))


def load(name: str) -> dict:
    if name not in _CACHE:
        if name not in available():
            raise Invalid(f'unknown theme {name}; available: {", ".join(available())}')
        _CACHE[name] = json.loads((THEMES_DIR / name / 'theme.json').read_text(encoding='utf-8'))
    return _CACHE[name]


def _obj(raw, where: str, allowed: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise Invalid(f'{where}: expected an object')
    extra = set(raw) - allowed
    if extra:
        raise Invalid(f'{where}: unknown key {sorted(extra)[0]} (allowed: {", ".join(sorted(allowed))})')
    return raw


def _bool(value, where: str) -> bool:
    if not isinstance(value, bool):
        raise Invalid(f'{where}: expected true or false')
    return value


def resolve(raw, where: str = 'desktop') -> dict | None:
    """Validate a desktop block and return it with every default filled in (None: no theme)."""
    if raw is None or raw is False:
        return None
    raw = _obj(raw, where, set(KEYS))
    if not isinstance(raw.get('theme'), str):
        raise Invalid(f'{where}.theme: required, one of {", ".join(available())}')
    if raw['theme'] not in available():
        raise Invalid(f'{where}.theme: expected one of {", ".join(available())}')
    m = load(raw['theme'])
    d = m['defaults']
    out: dict = {'theme': raw['theme']}
    w = raw.get('wallpaper', True)
    if w is False:
        out['wallpaper'] = None
    else:
        w = {} if w is True else _obj(w, f'{where}.wallpaper', {'scene', 'animated', 'fps'})
        scene = w.get('scene', d['wallpaper']['scene'])
        if scene not in m['scenes']:
            raise Invalid(f'{where}.wallpaper.scene: expected one of {", ".join(m["scenes"])}')
        fps = w.get('fps', d['wallpaper']['fps'])
        if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= 12:
            raise Invalid(f'{where}.wallpaper.fps: expected 1..12')
        out['wallpaper'] = {'scene': scene, 'fps': fps,
                            'animated': _bool(w.get('animated', d['wallpaper']['animated']), f'{where}.wallpaper.animated')}
    widgets = raw.get('widgets', d['widgets'])
    if not isinstance(widgets, list) or not all(isinstance(x, str) for x in widgets) or len(set(widgets)) != len(widgets):
        raise Invalid(f'{where}.widgets: expected a list of distinct names')
    for x in widgets:
        if x not in m['widgets']:
            raise Invalid(f'{where}.widgets: {x!r} is not a widget of this theme (expected: {", ".join(m["widgets"])})')
    if widgets and out['wallpaper'] is None:
        raise Invalid(f'{where}.widgets: the widgets are drawn on the theme wallpaper (set wallpaper or give no widgets)')
    out['widgets'] = widgets
    g = raw.get('greeting', True)
    if g is False:
        out['greeting'] = None
    else:
        g = {} if g is True else _obj(g, f'{where}.greeting', {'ascii', 'sysinfo'})
        out['greeting'] = {'ascii': _bool(g.get('ascii', d['greeting']['ascii']), f'{where}.greeting.ascii'),
                           'sysinfo': _bool(g.get('sysinfo', d['greeting']['sysinfo']), f'{where}.greeting.sysinfo')}
    dock = raw.get('dock', True)
    if dock is False:
        out['dock'] = None
    else:
        dock = {} if dock is True else _obj(dock, f'{where}.dock', {'apps'})
        apps = dock.get('apps')
        if apps is not None and (not isinstance(apps, list) or len(apps) > 16 or not all(
                isinstance(a, str) and a.endswith('.desktop') and '/' not in a for a in apps)):
            raise Invalid(f'{where}.dock.apps: expected up to 16 desktop file names like firefox.desktop')
        out['dock'] = {'apps': apps}
    out['system_theme'] = _bool(raw.get('system_theme', d['system_theme']), f'{where}.system_theme')
    out['editor'] = _bool(raw.get('editor', d['editor']), f'{where}.editor')
    return out


def apt(desktops: list[dict]) -> list[str]:
    """Packages the given resolved desktops need."""
    out: list[str] = ['papirus-icon-theme', 'rofi', 'xfce4-whiskermenu-plugin', 'librsvg2-common', 'wmctrl']
    for d in desktops:
        m = load(d['theme'])
        out += m['apt']
        wp = d['wallpaper']
        if (wp and wp['animated']) or d['widgets']:
            out += ['python3-gi', 'python3-gi-cairo', 'gir1.2-gtk-3.0', 'python3-numpy']
        if 'visualizer' in d['widgets']:
            out += ['pulseaudio-utils']
        if 'bonsai' in d['widgets']:
            out += ['cbonsai']
        if d['greeting'] and d['greeting']['sysinfo']:
            out += ['fastfetch']
    return list(dict.fromkeys(out))


def dock_files(d: dict, app_docks: list[str]) -> list[str]:
    m = load(d['theme'])
    if d['dock'] is None:
        return []
    base = d['dock']['apps'] if d['dock']['apps'] is not None else m['dock_defaults']
    return list(dict.fromkeys(list(base) + list(app_docks)))


def session_settings(d: dict, app_docks: list[str]) -> dict:
    """What ws-theme-session applies in a running Xfce session (xfconf) and starts."""
    m = load(d['theme'])
    art.use(m)
    font = m['font']
    return {
        'theme': d['theme'], 'wallpaper': d['wallpaper'], 'widgets': d['widgets'], 'system_theme': d['system_theme'],
        'dock': dock_files(d, app_docks) if d['dock'] is not None else None, 'font': font,
        'palette': m['palette'], 'scene_version': art.SCENE_VERSION,
        'xsettings': {'/Net/ThemeName': 'Adwaita-dark', '/Net/IconThemeName': art.NAME, '/Gtk/FontName': f'{font} 12',
                      '/Gtk/MonospaceFontName': f'{font} 12', '/Xft/Antialias': 0, '/Xft/HintStyle': 'hintfull'},
        'xfwm4': {'/general/theme': art.NAME, '/general/title_font': f'{font} Bold 12', '/general/use_compositing': True,
                  '/general/show_frame_shadow': False, '/general/show_popup_shadow': False,
                  '/general/title_alignment': 'center', '/general/button_layout': 'O|HMC'},
        'launcher': 'rofi -show drun -theme ~/.config/rofi/theme.rasi',
    }


def user_files(user: str, d: dict, app_docks: list[str]) -> dict[str, str]:
    """Whole files in the user's home that carry the theme (paths absolute)."""
    m = load(d['theme'])
    home = f'/home/{user}'
    files = {
        f'{home}/.local/share/workstation/theme.json': json.dumps(session_settings(d, app_docks), sort_keys=True) + '\n',
        f'{home}/.config/autostart/workstation-theme.desktop':
            '[Desktop Entry]\nType=Application\nName=Workstation theme\nExec=/usr/local/bin/ws-theme-session\n'
            'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n',
        f'{home}/.config/rofi/theme.rasi': style.rofi_theme(m),
        f'{home}/.config/gtk-3.0/gtk.css': style.gtk3_css(m),   # the panel and the dock need it even without system_theme
    }
    if d['system_theme']:
        files.update({
            f'{home}/.config/gtk-4.0/gtk.css': style.gtk4_css(m),
            f'{home}/.gtkrc-2.0': style.gtk2_rc(m),
            f'{home}/.config/xfce4/terminal/terminalrc': style.terminalrc(m),
        })
    if d['editor']:
        ext = f"{home}/{VSCODE_EXT.format(name=d['theme'])}"
        files[f'{ext}/package.json'] = style.vscode_package(m)
        files[f'{ext}/themes/{d["theme"]}-color-theme.json'] = style.vscode_theme(m)
    if d['greeting']:
        files[f'{home}/.config/workstation/logo.txt'] = style.logo_text(m) if d['greeting']['ascii'] else '\n'
        files[f'{home}/.config/workstation/fastfetch.jsonc'] = style.fastfetch_config(m, d['greeting']['sysinfo'])
    return files


VSCODE_EXT = '.var/app/com.visualstudio.code/data/vscode/extensions/workstation.{name}-1.0.0'
VSCODE_SETTINGS = '.var/app/com.visualstudio.code/config/Code/User/settings.json'


def user_seeds(user: str, d: dict) -> dict[str, str]:
    """Files written only when the user has none (or still has ours): settings the user normally edits."""
    if not d['editor']:
        return {}
    return {f'/home/{user}/{VSCODE_SETTINGS}': style.vscode_settings(load(d['theme']))}


BLOCK_BEGIN = '# >>> workstation theme (managed block, removed when the theme is switched off) >>>'
BLOCK_END = '# <<< workstation theme <<<'


def user_blocks(user: str, d: dict) -> dict[str, str]:
    """Managed blocks inside files the user also edits (path -> block body)."""
    if not d['greeting']:
        return {}
    return {f'/home/{user}/.bashrc': style.bashrc_block(load(d['theme']), d['greeting']['sysinfo'])}


def system_files(desktops: list[dict], app_icons=()) -> dict[str, str]:
    """Files every themed desktop needs (absolute paths, written as root); app_icons: icon names of the apps."""
    out: dict[str, str] = {}
    for d in desktops:
        m = load(d['theme'])
        art.use(m)
        out.update({f'/usr/share/icons/{art.NAME}/{rel}': t for rel, t in art.icon_theme(app_icons).items()})
        out.update({f'/usr/share/themes/{art.NAME}/xfwm4/{rel}': t for rel, t in art.xfwm4_theme().items()})
    return out

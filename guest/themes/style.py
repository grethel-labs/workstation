"""Text files of a theme that are not pictures: GTK 2/3/4 styles, panel, notifications, rofi, terminal, greeting, greeter.

Every function takes the theme manifest (palette, font, logo) and returns text; nothing here writes or runs anything.
"""
from __future__ import annotations

import json


def gtk3_css(m: dict) -> str:
    p, f = m['palette'], m['font']
    return f'''/* workstation theme {m['name']} (generated; removed when the theme is switched off) */
@define-color theme_selected_bg_color {p['lilac']};
@define-color theme_selected_fg_color {p['cream']};
@define-color theme_bg_color {p['violet']};
@define-color theme_base_color {p['deep']};
@define-color theme_fg_color {p['cream']};
@define-color theme_text_color {p['cream']};
@define-color accent_bg_color {p['lilac']};
@define-color accent_color {p['cyan']};
* {{ border-radius: 0; font-family: "{f}", monospace; text-shadow: none; box-shadow: none; }}
window, .background, dialog, .view, textview text, iconview {{ background-color: {p['violet']}; color: {p['cream']}; }}
.view, textview text, treeview.view, iconview, list, row {{ background-color: {p['deep']}; color: {p['cream']}; }}
headerbar, .titlebar, toolbar, .toolbar, .inline-toolbar, statusbar, actionbar, menubar, .menubar, notebook > header {{
  background-image: none; background-color: {p['violet']}; border: 0 solid {p['void']}; border-bottom-width: 2px; color: {p['cream']}; }}
button, entry, spinbutton, combobox button, .path-bar button {{
  border: 2px solid; border-color: {p['grey']} {p['void']} {p['void']} {p['grey']};
  background-image: none; background-color: {p['violet']}; color: {p['cream']}; padding: 2px 8px; min-height: 18px; }}
button:hover {{ background-color: {p['purple']}; }}
button:active, button:checked {{ border-color: {p['void']} {p['grey']} {p['grey']} {p['void']}; background-color: {p['deep']}; }}
button:disabled, entry:disabled {{ color: {p['grey']}; }}
entry, spinbutton {{ background-color: {p['deep']}; border-color: {p['void']} {p['grey']} {p['grey']} {p['void']}; }}
selection, *:selected, row:selected, treeview.view:selected {{ background-color: {p['lilac']}; color: {p['cream']}; }}
menu, .menu, .popup, tooltip, popover, popover.background {{ background-color: {p['deep']}; border: 2px solid {p['grey']}; color: {p['cream']}; }}
menuitem:hover, row:hover {{ background-color: {p['purple']}; }}
scrollbar slider {{ background-color: {p['purple']}; border: 2px solid {p['void']}; min-width: 12px; min-height: 12px; }}
scrollbar trough {{ background-color: {p['deep']}; }}
progressbar progress {{ background-color: {p['cyan']}; border-radius: 0; }}
progressbar trough, scale trough {{ background-color: {p['void']}; border: 2px solid {p['grey']}; }}
scale highlight {{ background-color: {p['cyan']}; }}
check, radio {{ background-color: {p['deep']}; border: 2px solid {p['grey']}; color: {p['cyan']}; }}
switch {{ background-color: {p['deep']}; border: 2px solid {p['grey']}; }}
switch:checked {{ background-color: {p['lilac']}; }}
#XfcePanelWindow, .xfce4-panel {{ background-color: {p['deep']}; background-image: none;
  border-top: 2px solid {p['grey']}; color: {p['cream']}; }}
.xfce4-panel button {{ border: 2px solid transparent; background: transparent; padding: 0 3px; }}
.xfce4-panel button:hover {{ border-color: {p['grey']} {p['void']} {p['void']} {p['grey']}; background-color: {p['violet']}; }}
#XfceNotifyWindow, .xfce4-notification {{ background-color: {p['deep']}; border: 3px solid {p['grey']}; color: {p['cream']}; }}
#XfceNotifyWindow label, .xfce4-notification label {{ color: {p['cream']}; }}
#XfceNotifyWindow button {{ border-color: {p['grey']}; }}
'''


def gtk4_css(m: dict) -> str:
    p = m['palette']
    names = {'window_bg_color': p['violet'], 'window_fg_color': p['cream'], 'view_bg_color': p['deep'],
             'view_fg_color': p['cream'], 'headerbar_bg_color': p['violet'], 'headerbar_fg_color': p['cream'],
             'card_bg_color': p['deep'], 'card_fg_color': p['cream'], 'popover_bg_color': p['deep'],
             'popover_fg_color': p['cream'], 'dialog_bg_color': p['violet'], 'dialog_fg_color': p['cream'],
             'sidebar_bg_color': p['deep'], 'sidebar_fg_color': p['cream'], 'accent_bg_color': p['lilac'],
             'accent_fg_color': p['cream'], 'accent_color': p['cyan']}
    return (f'/* workstation theme {m["name"]} (generated) */\n' + ''.join(f'@define-color {k} {v};\n' for k, v in names.items()) +
            f'* {{ border-radius: 0; font-family: "{m["font"]}", monospace; }}\n')


def gtk2_rc(m: dict) -> str:
    p = m['palette']
    scheme = '\\n'.join([f'bg_color:{p["violet"]}', f'fg_color:{p["cream"]}', f'base_color:{p["deep"]}', f'text_color:{p["cream"]}',
                          f'selected_bg_color:{p["lilac"]}', f'selected_fg_color:{p["cream"]}', f'tooltip_bg_color:{p["deep"]}',
                          f'tooltip_fg_color:{p["cream"]}'])
    return (f'# workstation theme {m["name"]} (generated)\ngtk-font-name = "{m["font"]} 12"\n'
            f'gtk-color-scheme = "{scheme}"\n')


def rofi_theme(m: dict) -> str:
    p = m['palette']
    return ('* {\n'
            f'  bg: {p["deep"]}; fg: {p["cream"]}; accent: {p["lilac"]}; edge: {p["grey"]}; dark: {p["void"]};\n'
            f'  background-color: transparent; text-color: @fg; font: "{m["font"]} 14";\n}}\n'
            'window { background-color: @bg; border: 3px; border-color: @edge; border-radius: 0; width: 34%; padding: 0; }\n'
            'mainbox { padding: 10px; border: 2px; border-color: @dark; }\n'
            'inputbar { padding: 6px 8px; background-color: @dark; children: [prompt, entry]; spacing: 8px; }\n'
            f'prompt {{ text-color: {p["cyan"]}; }}\n'
            'listview { lines: 9; margin: 8px 0 0 0; spacing: 2px; scrollbar: false; }\n'
            'element { padding: 4px 8px; }\n'
            'element selected { background-color: @accent; text-color: @fg; }\n'
            'element-icon { size: 24px; margin: 0 8px 0 0; }\n')


def terminalrc(m: dict) -> str:
    p = m['palette']
    palette = [p['void'], p['red'], '#6BD18A', p['amber'], p['lilac'], p['magenta'], p['cyan'], p['cream'],
               p['deep'], p['orange'], '#9CF0B3', '#FFE08A', '#A98BFF', '#F27AC8', p['ice'], '#FFFFFF']
    return ('[Configuration]\n'
            f'ColorForeground={p["cream"]}\nColorBackground={p["void"]}\nColorCursor={p["cyan"]}\n'
            f'ColorBold={p["amber"]}\nColorBoldUseDefault=FALSE\nColorPalette={";".join(palette)}\n'
            f'FontName={m["font"]} 14\nMiscMenubarDefault=FALSE\nMiscBordersDefault=TRUE\nScrollingBar=TERMINAL_SCROLLBAR_NONE\n'
            'BackgroundMode=TERMINAL_BACKGROUND_SOLID\nMiscCursorShape=TERMINAL_CURSOR_SHAPE_BLOCK\n')


def logo_text(m: dict) -> str:
    return '\n'.join(m['logo']) + '\n'


def fastfetch_config(m: dict, sysinfo: bool) -> str:
    p = m['palette']
    keys = {'type': 'custom', 'format': ''}
    modules = ['title', 'separator', 'os', 'kernel', 'uptime', 'packages', 'shell', 'de', 'wm', 'terminal', 'cpu', 'gpu',
               'memory', 'disk', 'break', 'colors'] if sysinfo else ['title', 'break']
    return json.dumps({
        '$schema': 'https://github.com/fastfetch-cli/fastfetch/raw/dev/doc/json_schema.json',
        'logo': {'type': 'file', 'source': '~/.config/workstation/logo.txt', 'color': {'1': 'magenta', '2': 'cyan'},
                 'padding': {'right': 3}},
        'display': {'color': {'keys': 'cyan', 'title': 'magenta', 'separator': 'yellow'}, 'separator': ' : '},
        'modules': modules}, indent=1) + '\n'


def bashrc_block(m: dict, sysinfo: bool) -> str:
    show = 'fastfetch -c ~/.config/workstation/fastfetch.jsonc 2>/dev/null || cat ~/.config/workstation/logo.txt' if sysinfo \
        else 'cat ~/.config/workstation/logo.txt'
    return ('[ -n "$PS1" ] && [ -t 1 ] && [ -z "$WS_GREETED" ] && { export WS_GREETED=1; ' + show + '; }\n')


def greeter_conf(m: dict, wallpaper: str) -> str:
    p = m['palette']
    return (f'# workstation theme {m["name"]} (generated)\n[greeter]\nbackground={wallpaper}\ntheme-name=Adwaita-dark\n'
            f'icon-theme-name={"".join(x.capitalize() for x in m["name"].split("-"))}\nfont-name={m["font"]} 14\n'
            'user-background=false\nindicators=~host;~spacer;~clock;~spacer;~session;~language;~a11y;~power\n'
            'clock-format=%a %d %b  %H:%M\n')


# --- VS Code (colour theme extension + first-run settings) -----------------------------------------------

def vscode_package(m: dict) -> str:
    return json.dumps({
        'name': m['name'], 'displayName': f"{m['label']} (workstation)", 'publisher': 'workstation', 'version': '1.0.0',
        'description': f"{m['label']} colours of the workstation desktop theme (generated)",
        'engines': {'vscode': '^1.60.0'}, 'categories': ['Themes'],
        # a colour theme is data only: without this VS Code disables it in Restricted Mode (untrusted folders)
        'capabilities': {'untrustedWorkspaces': {'supported': True}, 'virtualWorkspaces': True},
        'contributes': {'themes': [{'label': m['label'], 'uiTheme': 'vs-dark',
                                    'path': f"./themes/{m['name']}-color-theme.json"}]},
    }, indent=2) + '\n'


def vscode_theme(m: dict) -> str:
    p = m['palette']
    c = {
        'editor.background': p['void'], 'editor.foreground': p['cream'], 'editorCursor.foreground': p['amber'],
        'editor.selectionBackground': p['purple'] + '99', 'editor.lineHighlightBackground': p['deep'],
        'editorLineNumber.foreground': p['grey'], 'editorLineNumber.activeForeground': p['cream'],
        'editorIndentGuide.background1': p['violet'], 'editorWhitespace.foreground': p['violet'],
        'editorBracketMatch.border': p['cyan'], 'editorBracketMatch.background': p['violet'],
        'editorWidget.background': p['deep'], 'editorSuggestWidget.background': p['deep'],
        'editorSuggestWidget.selectedBackground': p['purple'],
        'sideBar.background': p['deep'], 'sideBar.foreground': p['grey'], 'sideBarTitle.foreground': p['cream'],
        'sideBarSectionHeader.background': p['violet'], 'activityBar.background': p['void'],
        'activityBar.foreground': p['cyan'], 'activityBar.inactiveForeground': p['grey'],
        'activityBarBadge.background': p['magenta'], 'activityBarBadge.foreground': p['cream'],
        'titleBar.activeBackground': p['violet'], 'titleBar.activeForeground': p['cream'],
        'titleBar.inactiveBackground': p['deep'], 'titleBar.inactiveForeground': p['grey'],
        'tab.activeBackground': p['void'], 'tab.activeForeground': p['cream'], 'tab.activeBorderTop': p['cyan'],
        'tab.inactiveBackground': p['deep'], 'tab.inactiveForeground': p['grey'], 'tab.border': p['void'],
        'editorGroupHeader.tabsBackground': p['deep'],
        'statusBar.background': p['lilac'], 'statusBar.foreground': p['cream'], 'statusBar.noFolderBackground': p['purple'],
        'statusBar.debuggingBackground': p['orange'],
        'panel.background': p['void'], 'panel.border': p['violet'], 'panelTitle.activeBorder': p['cyan'],
        'terminal.background': p['void'], 'terminal.foreground': p['cream'],
        'terminal.ansiBlack': p['void'], 'terminal.ansiRed': p['red'], 'terminal.ansiGreen': p['green'],
        'terminal.ansiYellow': p['amber'], 'terminal.ansiBlue': p['lilac'], 'terminal.ansiMagenta': p['magenta'],
        'terminal.ansiCyan': p['cyan'], 'terminal.ansiWhite': p['cream'],
        'input.background': p['deep'], 'input.border': p['purple'], 'focusBorder': p['cyan'],
        'button.background': p['magenta'], 'button.foreground': p['cream'], 'badge.background': p['magenta'],
        'list.activeSelectionBackground': p['purple'], 'list.hoverBackground': p['violet'],
        'list.focusBackground': p['purple'], 'scrollbarSlider.background': p['purple'] + '66',
        'scrollbarSlider.hoverBackground': p['lilac'] + '99', 'widget.shadow': p['void'],
        'editorError.foreground': p['red'], 'editorWarning.foreground': p['amber'], 'editorInfo.foreground': p['cyan'],
    }
    tokens = [
        (['comment'], p['grey'], 'italic'), (['string'], p['amber'], ''), (['constant.numeric', 'constant.language'], p['orange'], ''),
        (['keyword', 'storage'], p['magenta'], ''), (['entity.name.function', 'support.function'], p['cyan'], ''),
        (['entity.name.type', 'entity.name.class', 'support.class'], p['ice'], ''), (['variable'], p['cream'], ''),
        (['punctuation', 'meta.brace'], p['grey'], ''), (['entity.name.tag'], p['magenta'], ''),
        (['entity.other.attribute-name'], p['amber'], ''), (['invalid'], p['red'], ''),
    ]
    return json.dumps({
        'name': m['label'], 'type': 'dark', 'colors': {k: v for k, v in c.items()},
        'tokenColors': [{'scope': scope, 'settings': {'foreground': color, **({'fontStyle': style} if style else {})}}
                        for scope, color, style in tokens],
    }, indent=2) + '\n'


def vscode_settings(m: dict) -> str:
    return json.dumps({
        'workbench.colorTheme': m['label'],
        'editor.fontFamily': f"'{m['font']}', 'Terminus', monospace",
        'terminal.integrated.fontFamily': f"'{m['font']}', 'Terminus', monospace",
        'editor.fontSize': 15, 'editor.cursorStyle': 'block', 'editor.cursorBlinking': 'solid',
        'editor.fontLigatures': False, 'editor.minimap.enabled': False, 'window.titleBarStyle': 'custom',
    }, indent=2) + '\n'

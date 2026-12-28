import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'guest'))

import apps as appslib  # noqa: E402
import themes  # noqa: E402
from themes import art, style  # noqa: E402
from retro_desktop import Sky, bands, human_rate, uptime_text  # noqa: E402
import test_guest  # noqa: E402
from test_guest import document  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation.config import ConfigError  # noqa: E402

M = themes.load('retro-space')
DESK = {'theme': 'retro-space'}


class ThemeParts(unittest.TestCase):
    def setUp(self):
        art.use(M)

    def test_icons_for_vscode_and_minecraft(self):
        files = art.icon_theme()
        for name in ('com.visualstudio.code', 'org.prismlauncher.PrismLauncher'):
            self.assertIn(f'scalable/apps/{name}.svg', files)

    def names(self, icons=()):
        return {Path(f).stem for f in art.icon_theme(list(icons))}

    def test_every_dock_entry_has_an_icon_in_the_theme(self):
        # no foreign icon in the dock: the default launchers and every app of the catalogue
        have = self.names(s for a in appslib.CATALOG for s in appslib.normalize({'id': a}, ['ben'])['icons'])
        for desktop, wanted in M['dock_icons'].items():
            self.assertTrue(have & set(wanted), desktop)
        self.assertEqual(set(M['dock_icons']), set(M['dock_defaults']))
        for app in appslib.CATALOG:
            spec = appslib.normalize({'id': app}, ['ben'])
            if spec['dock']:
                self.assertTrue(spec['icons'], app)
                self.assertTrue(set(spec['icons']) & self.names(spec['icons']), app)

    def test_an_app_without_sprite_gets_a_generated_tile_with_its_initial(self):
        files = art.icon_theme(['com.anthropic.claude'])
        svg = files['scalable/apps/com.anthropic.claude.svg']
        self.assertIn('<rect', svg)
        self.assertNotEqual(svg, files['scalable/apps/com.visualstudio.code.svg'])
        self.assertNotEqual(art.icon_theme(['org.x.Zed'])['scalable/apps/org.x.Zed.svg'], svg)   # another letter
        self.assertEqual(art.icon_theme(['com.anthropic.claude']), files)                      # deterministic

    def test_names_with_a_sprite_keep_their_sprite(self):
        files = art.icon_theme(['com.visualstudio.code'])
        self.assertEqual(files['scalable/apps/com.visualstudio.code.svg'], art.icon_theme()['scalable/apps/com.visualstudio.code.svg'])

    def test_panel_plugin_icons_are_themed(self):
        have = self.names()
        for name in ('org.xfce.panel.applicationsmenu', 'xfce4-whiskermenu', 'audio-volume-high-symbolic',
                     'audio-volume-muted-symbolic', 'network-wireless-signal-excellent-symbolic',
                     'network-wired-symbolic', 'org.xfce.panel.showdesktop', 'com.discordapp.Discord',
                     'org.gnome.Software'):
            self.assertIn(name, have)

    def test_manifest_sprites_are_16x16_and_use_known_colours(self):
        for name, rows in M['sprites'].items():
            self.assertEqual({len(r) for r in rows}, {16}, name)
            self.assertEqual(len(rows), 16, name)
            self.assertLessEqual(set(''.join(rows)), set('.' + ''.join(M['sprite_colors'])), name)

    def test_palette_is_hex_and_logo_fits_a_terminal(self):
        self.assertTrue(all(len(c) == 7 and c[0] == '#' for c in M['palette'].values()))
        self.assertLessEqual(max(len(line) for line in M['logo']), 40)

    def test_icon_theme_names_the_app_icons(self):
        files = art.icon_theme()
        self.assertIn('Inherits=Papirus-Dark', files['index.theme'])
        for name in ('utilities-terminal', 'web-browser', 'google-chrome', 'user-trash', 'org.xfce.filemanager',
                     'org.xfce.webbrowser', 'org.xfce.appfinder'):
            self.assertTrue(any(f.endswith(f'/{name}.svg') for f in files), name)

    def test_xfwm4_theme_is_complete(self):
        files = art.xfwm4_theme()
        for state in ('active', 'inactive'):
            for part in ('title-1', 'title-3', 'title-5', 'left', 'right', 'bottom', 'top-left', 'top-right',
                         'bottom-left', 'bottom-right', 'close', 'maximize', 'maximize-toggled', 'hide', 'menu',
                         'shade', 'shade-toggled', 'stick', 'stick-toggled'):
                self.assertIn(f'{part}-{state}.xpm', files)
        for name, text in files.items():
            if name.endswith('.xpm'):
                lines = text.split('\n')
                w, h, n, _ = (int(v) for v in lines[2].strip('",').split())
                rows = [l.strip(',').strip('"') for l in lines[3 + n:3 + n + h]]
                self.assertEqual({len(r) for r in rows}, {w}, name)

    def test_scenes_are_deterministic_and_the_city_has_actors(self):
        a, actors = art.render_scene('city', 160, 90)
        b, _ = art.render_scene('city', 160, 90)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 160 * 90 * 3)
        self.assertTrue(actors['windows'] and actors['rail_y'])
        data = art.png(160, 90, a, 3)
        self.assertEqual(int.from_bytes(data[16:20], 'big'), 480)
        _, space = art.render_scene('space', 120, 68)
        self.assertEqual(space['windows'], [])

    def test_styles_carry_font_and_palette(self):
        self.assertIn('Terminus', style.gtk3_css(M))
        self.assertIn('#7A4CD6', style.gtk4_css(M))
        self.assertIn('accent_bg_color', style.gtk4_css(M))
        self.assertIn('gtk-color-scheme', style.gtk2_rc(M))
        self.assertIn('"logo"', style.fastfetch_config(M, True))
        self.assertNotIn('"os"', style.fastfetch_config(M, False))
        self.assertIn('fastfetch', style.bashrc_block(M, True))
        self.assertNotIn('fastfetch', style.bashrc_block(M, False))
        self.assertIn('background=', style.greeter_conf(M, '/x.png'))

    def test_no_secrets_in_theme_files(self):
        text = json.dumps(themes.user_files('x', themes.resolve(DESK), []))
        self.assertNotIn('password', text.lower())


class Resolve(unittest.TestCase):
    def test_defaults(self):
        d = themes.resolve(DESK)
        self.assertEqual(d['wallpaper'], {'scene': 'city', 'fps': 4, 'animated': True})
        self.assertEqual(d['widgets'], ['clock', 'sysinfo'])
        self.assertTrue(d['greeting']['ascii'] and d['system_theme'])

    def test_app_icons_are_declared_by_the_app(self):
        self.assertIn('com.visualstudio.code', appslib.normalize({'id': 'vscode'}, ['ben'])['icons'])
        spec = appslib.normalize({'id': 'claude', 'flatpak': ['com.anthropic.Claude'], 'dock': 'com.anthropic.Claude.desktop'}, ['ben'])
        self.assertEqual(spec['icons'], ['com.anthropic.Claude'])   # default: the name of the desktop file
        spec = appslib.normalize({'id': 'claude', 'flatpak': ['com.anthropic.Claude'], 'icons': ['claude', 'anthropic']}, ['ben'])
        self.assertEqual(spec['icons'], ['claude', 'anthropic'])
        with self.assertRaises(appslib.Invalid):
            appslib.normalize({'id': 'claude', 'flatpak': ['com.anthropic.Claude'], 'icons': ['../x']}, ['ben'])

    def test_every_part_switches_off(self):
        d = themes.resolve({'theme': 'retro-space', 'wallpaper': False, 'widgets': [], 'greeting': False, 'dock': False,
                            'system_theme': False})
        self.assertEqual((d['wallpaper'], d['widgets'], d['greeting'], d['dock'], d['system_theme']), (None, [], None, None, False))

    def test_editor_part_defaults_on_and_switches_off(self):
        self.assertTrue(themes.resolve({'theme': 'retro-space'})['editor'])
        self.assertFalse(themes.resolve({'theme': 'retro-space', 'editor': False})['editor'])

    def test_off_values(self):
        self.assertIsNone(themes.resolve(None))
        self.assertIsNone(themes.resolve(False))

    def test_rejects_with_clear_messages(self):
        cases = {
            'unknown key': ({'theme': 'retro-space', 'colour': 'red'}, 'unknown key colour'),
            'no theme': ({'widgets': []}, 'desktop.theme: required'),
            'bad theme': ({'theme': 'neon'}, 'desktop.theme'),
            'bad widget': ({'theme': 'retro-space', 'widgets': ['tetris']}, "'tetris' is not a widget"),
            'duplicate widget': ({'theme': 'retro-space', 'widgets': ['clock', 'clock']}, 'distinct'),
            'bad scene': ({'theme': 'retro-space', 'wallpaper': {'scene': 'beach'}}, 'wallpaper.scene'),
            'bad fps': ({'theme': 'retro-space', 'wallpaper': {'fps': 60}}, 'wallpaper.fps'),
            'bad bool': ({'theme': 'retro-space', 'system_theme': 'yes'}, 'system_theme'),
            'bad editor': ({'theme': 'retro-space', 'editor': 'dark'}, 'editor'),
            'bad dock': ({'theme': 'retro-space', 'dock': {'apps': ['../x.desktop']}}, 'dock.apps'),
            'widgets without wallpaper': ({'theme': 'retro-space', 'wallpaper': False}, 'drawn on the theme wallpaper'),
            'unknown nested key': ({'theme': 'retro-space', 'greeting': {'art': True}}, 'unknown key art'),
        }
        for name, (raw, text) in cases.items():
            with self.subTest(name), self.assertRaises(themes.Invalid) as ctx:
                themes.resolve(raw)
            self.assertIn(text, str(ctx.exception))

    def test_apt_follows_the_parts(self):
        plain = themes.apt([themes.resolve({'theme': 'retro-space', 'widgets': [], 'wallpaper': {'animated': False},
                                            'greeting': False})])
        self.assertNotIn('python3-gi', plain)
        self.assertNotIn('cbonsai', plain)
        self.assertIn('fonts-terminus', plain)
        full = themes.apt([themes.resolve({'theme': 'retro-space', 'widgets': ['visualizer', 'bonsai']})])
        for pkg in ('python3-gi-cairo', 'pulseaudio-utils', 'cbonsai', 'fastfetch', 'python3-numpy'):
            self.assertIn(pkg, full)


class DesktopSize(unittest.TestCase):
    """retro_desktop.py with stand-ins for GTK: the window follows the screen's logical size."""

    def test_a_scaling_change_without_another_screen_size_rebuilds_the_window(self):
        import retro_desktop
        screen = mock.MagicMock()
        screen.get_width.return_value, screen.get_height.return_value = 1080, 1926
        connected, sizes = {}, []
        win = mock.MagicMock()
        win.connect.side_effect = lambda signal, handler: connected.__setitem__(signal, handler)
        win.resize.side_effect = lambda w, h: sizes.append((w, h))
        repo = mock.MagicMock()
        repo.Gtk.Window.return_value = win
        repo.Gdk.Screen.get_default.return_value = screen
        repo.GLib.idle_add.side_effect = lambda f: f()
        gi = mock.MagicMock(repository=repo)
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / 'theme.json'
            config.write_text(json.dumps({'theme': 'retro-space', 'widgets': [],
                                          'wallpaper': {'scene': 'space', 'animated': False, 'fps': 4}}))
            with mock.patch.dict(sys.modules, {'gi': gi, 'gi.repository': repo, 'cairo': mock.MagicMock()}), \
                    mock.patch.dict(os.environ, {'HOME': home}), \
                    mock.patch.object(sys, 'argv', ['retro_desktop.py', '--config', str(config)]):
                self.assertEqual(retro_desktop.main(), 0)
                # Xfce scales by two only after the screen has its new size: the logical size halves
                screen.get_width.return_value, screen.get_height.return_value = 540, 963
                connected['notify::scale-factor'](win, None)
        self.assertEqual(sizes, [(1080, 1926), (540, 963)])


class SkyMotion(unittest.TestCase):
    def sky(self):
        art.use(M)
        _, actors = art.render_scene('city', 480, 270)
        return Sky(480, 270, actors)

    def test_things_stay_on_the_grid_and_repaints_are_small(self):
        sky = self.sky()
        total = 0
        for _ in range(1200):   # five minutes at 4 per second: trains, ships and meteors all pass
            for x, y, w, h in sky.step(0.25):
                total += w * h
        for sx, sy, *_ in sky.stars:
            self.assertTrue(0 <= sx < 480 and 0 <= sy < 270)
        self.assertLess(total / 1200, 0.03 * 480 * 270)

    def test_train_and_ship_cross_and_leave(self):
        sky = self.sky()
        seen = set()
        for _ in range(2400):
            sky.step(0.25)
            seen |= {n for n, v in (('train', sky.train), ('ship', sky.ship)) if v is not None}
        self.assertEqual(seen, {'train', 'ship'})

    def test_helpers(self):
        self.assertEqual(human_rate(512), '512B')
        self.assertEqual(human_rate(2048), '2.0K')
        self.assertEqual(uptime_text(90061), '1d 01:01')

    @unittest.skipUnless(__import__('importlib').util.find_spec('numpy'), 'numpy is installed in the guest, not necessarily here')
    def test_visualizer_bands_react_to_a_tone_and_stay_quiet_for_silence(self):
        import numpy as np
        t = np.arange(1024) / 22050.0
        tone = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype('float32')
        loud, quiet = bands(tone, 20), bands(np.zeros(1024, dtype='float32'), 20)
        self.assertEqual(len(loud), 20)
        self.assertGreater(max(loud), 0.5)
        self.assertEqual(max(quiet), 0.0)


class ThemeConfig(unittest.TestCase):
    def test_no_desktop_by_default(self):
        cfg = load_dict(EXAMPLE)
        self.assertTrue(all(u.desktop is None for u in cfg.workstations[0].users))

    def test_per_user_and_workstation_default(self):
        d = copy.deepcopy(EXAMPLE)
        ws = d['workstations'][0]
        ws['desktop'] = {'theme': 'retro-space', 'widgets': ['clock']}
        ws['users'][0]['desktop'] = False   # this one opts out
        ws['users'][1]['desktop'] = {'theme': 'retro-space', 'wallpaper': {'scene': 'space', 'animated': False}}
        users = load_dict(d).workstations[0].users
        self.assertIsNone(users[0].desktop)
        self.assertEqual(users[1].desktop['wallpaper'], {'scene': 'space', 'fps': 4, 'animated': False})
        self.assertEqual(load_dict(d).workstations[0].desktop['widgets'], ['clock'])

    def test_older_short_form_still_works_but_not_with_desktop(self):
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][1].update(theme='retro-space', animated=False)
        user = load_dict(d).workstations[0].users[1]
        self.assertFalse(user.desktop['wallpaper']['animated'])
        d['workstations'][0]['users'][1]['desktop'] = DESK
        with self.assertRaises(ConfigError):
            load_dict(d)

    def test_errors_name_the_path(self):
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][1]['desktop'] = {'theme': 'retro-space', 'widgets': ['tetris']}
        with self.assertRaises(ConfigError) as ctx:
            load_dict(d)
        self.assertIn('users[1].desktop.widgets', str(ctx.exception))

    def test_schema_describes_the_block(self):
        schema = json.loads((ROOT / 'config/schema.json').read_text())
        self.assertIn('desktop', schema['$defs'])


class ThemeProvision(unittest.TestCase):
    _P = test_guest.ProvisionDryRun
    setUp, tearDown, run_provision, commands, read, exists = _P.setUp, _P.tearDown, _P.run_provision, _P.commands, _P.read, _P.exists

    def doc(self, desktop=None, **over):
        doc = document(**over)
        if desktop is not None:
            doc['users'][1]['desktop'] = desktop
        return doc

    def owned(self, user='ben'):
        return json.loads(self.read(f'/home/{user}/.local/share/workstation/theme-owned.json'))

    def test_themed_user_gets_the_theme_others_stay(self):
        self.run_provision(self.doc(DESK))
        s = json.loads(self.read('/home/ben/.local/share/workstation/theme.json'))
        self.assertEqual(s['wallpaper']['scene'], 'city')
        self.assertIn('xfce4-terminal.desktop', s['dock'])
        self.assertIn('ws-theme-session', self.read('/home/ben/.config/autostart/workstation-theme.desktop'))
        self.assertIn('Terminus', self.read('/home/ben/.config/gtk-3.0/gtk.css'))
        self.assertIn('accent_bg_color', self.read('/home/ben/.config/gtk-4.0/gtk.css'))
        self.assertIn('fastfetch', self.read('/home/ben/.bashrc'))
        self.assertTrue(self.exists('/usr/share/icons/RetroSpace/index.theme'))
        self.assertTrue(self.exists('/usr/share/themes/RetroSpace/xfwm4/themerc'))
        for f in ('retro_desktop.py', 'themes/__init__.py', 'themes/art.py', 'themes/retro-space/theme.json', 'dock.py'):
            self.assertTrue(self.exists(f'/usr/local/lib/workstation/{f}'), f)
        self.assertFalse(self.exists('/home/carl/.config/autostart/workstation-theme.desktop'))
        self.assertFalse(self.exists('/home/anna/.local/share/workstation/theme.json'))
        install = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'] and 'xfce4' in c['argv'])
        for pkg in ('fonts-terminus', 'python3-gi-cairo', 'fastfetch'):
            self.assertIn(pkg, install)

    def test_apps_come_after_the_broken_docks_are_healed(self):
        import provision
        doc = self.doc(apps=appslib.validate([{'id': 'vscode'}], ['anna', 'ben', 'carl']))
        doc['users'][1]['desktop'] = themes.resolve(DESK, 'users.ben.desktop')
        ran = []
        envs = lambda name: [{'DISPLAY': ':0', 'DBUS_SESSION_BUS_ADDRESS': 'console'}] if name == 'ben' else []
        with mock.patch.object(provision, 'session_envs', envs), mock.patch.object(provision, 'write'), \
                mock.patch.object(provision, 'DRYRUN', True), \
                mock.patch.object(provision, 'run', lambda argv, **kw: ran.append(argv)):
            provision.setup_dock(doc)
        verbs = [a[next(i for i, x in enumerate(a) if x.endswith('/dock.py')) + 1] for a in ran]
        self.assertEqual(verbs[0], 'heal')
        self.assertEqual(set(verbs[1:]), {'add'})
        self.assertIn('xfce4-terminal.desktop', ran[0])

    def test_no_theme_installs_nothing_of_it(self):
        self.run_provision(document())
        self.assertFalse(self.exists('/usr/share/icons/RetroSpace/index.theme'))
        self.assertFalse(self.exists('/home/ben/.bashrc'))
        install = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'] and 'xfce4' in c['argv'])
        self.assertNotIn('fonts-terminus', install)

    def test_theme_replaces_the_mood_of_that_user_only(self):
        import mood as moodlib
        doc = self.doc(DESK)
        doc['mood'] = moodlib.from_palette('cyber')
        self.run_provision(doc)
        self.assertEqual(self.read('/etc/workstation/mood-users').split(), ['anna', 'carl'])
        self.assertFalse(self.exists('/home/ben/.config/autostart/workstation-rice.desktop'))
        self.assertTrue(self.exists('/home/carl/.config/autostart/workstation-rice.desktop'))

    def test_switching_the_theme_off_leaves_nothing_behind(self):
        self.run_provision(self.doc({'theme': 'retro-space', 'widgets': ['clock', 'bonsai']}))
        written = self.owned()
        self.assertTrue(written['files'] and written['blocks'])
        self.run_provision(document())
        for path in written['files']:
            self.assertFalse(self.exists(path), path)
        rc = self.root / 'home/ben/.bashrc'
        self.assertNotIn('workstation theme', rc.read_text() if rc.exists() else '')
        self.assertFalse(self.exists('/home/ben/.local/share/workstation/theme-owned.json'))

    EXT = '/home/ben/.var/app/com.visualstudio.code/data/vscode/extensions/workstation.retro-space-1.0.0'
    SETTINGS = '/home/ben/.var/app/com.visualstudio.code/config/Code/User/settings.json'

    def test_vscode_theme_and_settings_are_written(self):
        self.run_provision(self.doc(DESK))
        pkg = json.loads(self.read(self.EXT + '/package.json'))
        self.assertTrue(pkg['capabilities']['untrustedWorkspaces']['supported'])   # else off in Restricted Mode
        label = pkg['contributes']['themes'][0]
        theme = json.loads(self.read(f"{self.EXT}/{label['path'].lstrip('./')}"))
        self.assertEqual(theme['type'], 'dark')
        self.assertEqual(theme['colors']['editor.background'].lower(), M['palette']['void'].lower())
        settings = json.loads(self.read(self.SETTINGS))
        self.assertEqual(settings['workbench.colorTheme'], label['label'])
        self.assertIn('Terminus', settings['editor.fontFamily'])

    def test_a_vscode_settings_file_of_the_user_is_never_replaced(self):
        mine = self.root / self.SETTINGS.lstrip('/')
        mine.parent.mkdir(parents=True)
        mine.write_text('{"editor.fontSize": 20}\n')
        self.run_provision(self.doc(DESK))
        self.assertEqual(mine.read_text(), '{"editor.fontSize": 20}\n')
        self.assertTrue(self.exists(self.EXT + '/package.json'))
        self.run_provision(document())
        self.assertEqual(mine.read_text(), '{"editor.fontSize": 20}\n')
        self.assertFalse(self.exists(self.EXT + '/package.json'))

    def test_vscode_part_switches_off_cleanly(self):
        self.run_provision(self.doc(DESK))
        self.run_provision(self.doc({'theme': 'retro-space', 'editor': False}))
        self.assertFalse(self.exists(self.EXT + '/package.json'))
        self.assertFalse(self.exists(self.SETTINGS))
        self.assertTrue(self.exists('/home/ben/.config/gtk-3.0/gtk.css'))

    def test_icons_of_the_users_apps_reach_the_icon_theme(self):
        self.run_provision(self.doc(DESK, apps=[{'id': 'claude', 'flatpak': ['com.anthropic.Claude'],
                                                  'dock': 'com.anthropic.Claude.desktop'}]))
        self.assertTrue(self.exists('/usr/share/icons/RetroSpace/scalable/apps/com.anthropic.Claude.svg'))

    def test_switching_one_part_off_removes_only_its_files(self):
        self.run_provision(self.doc(DESK))
        self.run_provision(self.doc({'theme': 'retro-space', 'greeting': False, 'system_theme': False}))
        self.assertFalse(self.exists('/home/ben/.config/workstation/logo.txt'))
        self.assertFalse(self.exists('/home/ben/.config/xfce4/terminal/terminalrc'))
        self.assertFalse(self.exists('/home/ben/.gtkrc-2.0'))
        self.assertNotIn('fastfetch', self.read('/home/ben/.bashrc'))
        self.assertTrue(self.exists('/home/ben/.config/gtk-3.0/gtk.css'))   # the panel still needs it

    def test_hand_changed_files_stay(self):
        self.run_provision(self.doc(DESK))
        path = self.root / 'home/ben/.config/rofi/theme.rasi'
        path.write_text('/* mine */\n')
        self.run_provision(document())
        self.assertEqual(path.read_text(), '/* mine */\n')

    def test_a_user_bashrc_is_kept_around_the_block(self):
        self.run_provision(self.doc({'theme': 'retro-space', 'greeting': False}))
        rc = self.root / 'home/ben/.bashrc'
        rc.write_text('alias ll="ls -l"\n')
        self.run_provision(self.doc(DESK))
        self.assertIn('alias ll', rc.read_text())
        self.assertIn('fastfetch', rc.read_text())
        self.run_provision(document())
        self.assertEqual(rc.read_text().strip(), 'alias ll="ls -l"')

    def test_bad_desktop_refused(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(ROOT / 'guest/provision.py'), 'apply'],
                           input=json.dumps(self.doc({'theme': 'retro-space', 'widgets': ['x']})),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2)
        self.assertIn('widgets', p.stdout + p.stderr)

    def test_greeter_follows_the_console_user_theme(self):
        doc = document()
        doc['users'][0]['desktop'] = DESK   # anna is the console user
        self.run_provision(doc)
        self.assertIn('Terminus', self.read('/etc/lightdm/lightdm-gtk-greeter.conf.d/50-workstation-theme.conf'))
        self.run_provision(document())
        self.assertFalse(self.exists('/etc/lightdm/lightdm-gtk-greeter.conf.d/50-workstation-theme.conf'))


if __name__ == '__main__':
    unittest.main()

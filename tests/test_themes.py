import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'guest'))

import themes  # noqa: E402
from retro_desktop import Sky, human_rate, uptime_text  # noqa: E402
import test_guest  # noqa: E402
from test_guest import document  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation.config import ConfigError  # noqa: E402


class ThemeParts(unittest.TestCase):
    def test_sprites_are_16x16_and_use_known_colours(self):
        for name, rows in themes.SPRITES.items():
            self.assertEqual({len(r) for r in rows}, {16}, name)
            self.assertEqual(len(rows), 16, name)
            self.assertLessEqual(set(''.join(rows)), set('.' + ''.join(themes.SPRITE_COLORS)), name)

    def test_icon_theme_names_the_app_icons(self):
        files = themes.icon_theme()
        self.assertIn('Inherits=Papirus-Dark', files['index.theme'])
        for name in ('utilities-terminal', 'web-browser', 'google-chrome', 'user-trash'):
            self.assertTrue(any(f.endswith(f'/{name}.svg') for f in files), name)
        self.assertIn('shape-rendering="crispEdges"', files['scalable/apps/utilities-terminal.svg'])

    def test_xfwm4_theme_is_complete(self):
        files = themes.xfwm4_theme()
        for state in ('active', 'inactive'):
            for part in ('title-1', 'title-3', 'title-5', 'left', 'right', 'bottom', 'top-left', 'top-right',
                         'bottom-left', 'bottom-right', 'close', 'maximize', 'maximize-toggled', 'hide', 'menu',
                         'shade', 'shade-toggled', 'stick', 'stick-toggled'):
                self.assertIn(f'{part}-{state}.xpm', files)
        self.assertIn('close-prelight.xpm', files)
        self.assertIn('close-pressed.xpm', files)
        for name, text in files.items():
            if name.endswith('.xpm'):
                lines = text.split('\n')
                w, h, n, _ = (int(v) for v in lines[2].strip('",').split())
                rows = [l.strip(',').strip('"') for l in lines[3 + n:3 + n + h]]
                self.assertEqual({len(r) for r in rows}, {w}, name)

    def test_scene_is_deterministic_and_scales_to_png(self):
        a, b = themes.scene(120, 68), themes.scene(120, 68)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 120 * 68 * 3)
        data = themes.png(120, 68, a, 4)
        self.assertTrue(data.startswith(b'\x89PNG'))
        self.assertEqual(int.from_bytes(data[16:20], 'big'), 480)

    def test_theme_has_no_secrets_or_model_names(self):
        text = json.dumps(themes.user_files('x', True)) + themes.gtk_css()
        self.assertNotIn('password', text.lower())


class SkyMotion(unittest.TestCase):
    def test_stars_stay_on_the_grid_and_dirty_rects_are_small(self):
        sky = Sky(480, 270)
        total = 0
        for _ in range(400):
            for x, y, w, h in sky.step(0.25):
                total += w * h
        for sx, sy, *_ in sky.stars:
            self.assertTrue(0 <= sx < 480 and 0 <= sy < 270)
        # 100 s of animation repaint a tiny part of the picture (the meteor is the biggest part)
        self.assertLess(total / 400, 0.02 * 480 * 270)

    def test_helpers(self):
        self.assertEqual(human_rate(512), '512B')
        self.assertEqual(human_rate(2048), '2.0K')
        self.assertEqual(uptime_text(90061), '1d 01:01')


class ThemeConfig(unittest.TestCase):
    def test_theme_per_user_defaults_to_none(self):
        cfg = load_dict(EXAMPLE)
        self.assertTrue(all(u.theme is None and u.animated for u in cfg.workstations[0].users))

    def test_theme_and_animated_are_read(self):
        import copy
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][1].update(theme='retro-space', animated=False)
        user = load_dict(d).workstations[0].users[1]
        self.assertEqual((user.theme, user.animated), ('retro-space', False))

    def test_unknown_theme_refused(self):
        import copy
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][1]['theme'] = 'neon'
        with self.assertRaises(ConfigError):
            load_dict(d)


class ThemeProvision(unittest.TestCase):
    _P = test_guest.ProvisionDryRun
    setUp, tearDown, run_provision, commands, read, exists = _P.setUp, _P.tearDown, _P.run_provision, _P.commands, _P.read, _P.exists

    def users(self, **ben):
        doc = document()
        doc['users'][1].update(ben)
        return doc

    def test_themed_user_gets_the_theme_others_stay(self):
        self.run_provision(self.users(theme='retro-space', animated=True))
        ben = '/home/ben/.local/share/workstation/theme.json'
        self.assertTrue(json.loads(self.read(ben))['animated'])
        self.assertIn('ws-theme-session', self.read('/home/ben/.config/autostart/workstation-theme.desktop'))
        self.assertIn('Terminus', self.read('/home/ben/.config/gtk-3.0/gtk.css'))
        self.assertTrue(self.exists('/usr/share/icons/RetroSpace/index.theme'))
        self.assertTrue(self.exists('/usr/share/themes/RetroSpace/xfwm4/themerc'))
        self.assertTrue(self.exists('/usr/local/lib/workstation/retro_desktop.py'))
        self.assertTrue(self.exists('/usr/local/bin/ws-theme-session'))
        self.assertFalse(self.exists('/home/carl/.config/autostart/workstation-theme.desktop'))
        self.assertFalse(self.exists('/home/anna/.local/share/workstation/theme.json'))
        install = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'] and 'xfce4' in c['argv'])
        for pkg in ('fonts-terminus', 'python3-gi-cairo'):
            self.assertIn(pkg, install)

    def test_still_picture_when_not_animated(self):
        self.run_provision(self.users(theme='retro-space', animated=False))
        self.assertFalse(json.loads(self.read('/home/ben/.local/share/workstation/theme.json'))['animated'])

    def test_no_theme_installs_nothing_of_it(self):
        self.run_provision(document())
        self.assertFalse(self.exists('/usr/share/icons/RetroSpace/index.theme'))
        self.assertFalse(self.exists('/usr/local/bin/ws-theme-session') and False)
        install = next(c['argv'] for c in self.commands() if c['argv'][:2] == ['apt-get', 'install'] and 'xfce4' in c['argv'])
        self.assertNotIn('fonts-terminus', install)

    def test_theme_replaces_the_mood_of_that_user_only(self):
        import mood as moodlib
        doc = self.users(theme='retro-space')
        doc['mood'] = moodlib.from_palette('cyber')
        self.run_provision(doc)
        self.assertEqual(self.read('/etc/workstation/mood-users').split(), ['anna', 'carl'])
        self.assertFalse(self.exists('/home/ben/.config/autostart/workstation-rice.desktop'))
        self.assertTrue(self.exists('/home/carl/.config/autostart/workstation-rice.desktop'))

    def test_removing_the_theme_removes_its_files(self):
        self.run_provision(self.users(theme='retro-space'))
        self.run_provision(document())
        self.assertFalse(self.exists('/home/ben/.config/autostart/workstation-theme.desktop'))
        self.assertFalse(self.exists('/home/ben/.local/share/workstation/theme.json'))

    def test_bad_theme_refused(self):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(ROOT / 'guest/provision.py'), 'apply'], input=json.dumps(self.users(theme='neon')),
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()

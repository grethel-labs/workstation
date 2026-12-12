import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import ambilight  # noqa: E402
import mood  # noqa: E402
import tvcec  # noqa: E402

OWNER_EDGES = [{'side': 'bottom', 'count': 36, 'direction': 'right_to_left'},
               {'side': 'left', 'count': 43, 'direction': 'bottom_to_top'},
               {'side': 'top', 'count': 79, 'direction': 'left_to_right'},
               {'side': 'right', 'count': 43, 'direction': 'top_to_bottom'},
               {'side': 'bottom', 'count': 39, 'direction': 'right_to_left'}]


class MoodTest(unittest.TestCase):
    def test_palette_has_the_owners_moods(self):
        moods = mood.palette()['moods']
        self.assertEqual(len(moods), 40)
        self.assertEqual(moods['cyber']['colors']['primary'], '#32DBE8')

    def test_validate(self):
        doc = mood.from_palette('ocean', 4)
        self.assertEqual(mood.validate(doc), doc)
        for bad in ({**doc, 'id': 'Bad Id'}, {**doc, 'colors': {**doc['colors'], 'primary': '#12345'}},
                    {**doc, 'colors': {'primary': '#123456'}}, {**doc, 'motion': {'intensity': 101}},
                    {**doc, 'labels': {'en': '<script>'}}, {**doc, 'version': 2}):
            with self.subTest(bad=bad):
                with self.assertRaises(mood.Invalid):
                    mood.validate(bad)

    def test_wallpaper_follows_colours_and_motion(self):
        calm, party = mood.from_palette('zen'), mood.from_palette('party')
        self.assertIn('#121915', mood.wallpaper_svg(calm))
        self.assertGreater(mood.wallpaper_svg(party).count('<circle'), mood.wallpaper_svg(calm).count('<circle'))

    def test_terminal_has_16_colours(self):
        rc = mood.terminalrc(mood.from_palette('forest'))
        self.assertEqual(len(rc.split('ColorPalette=')[1].split('\n')[0].split(';')), 16)


class AmbilightTest(unittest.TestCase):
    def test_owners_layout(self):
        leds = ambilight.leds(OWNER_EDGES, 0.07)
        self.assertEqual(len(leds), 240)
        first, corner = leds[0], leds[35]
        self.assertLess(first['hmax'], 0.5)  # bottom-left half, starting at the gap
        self.assertAlmostEqual(first['hmax'], 0.465, places=3)
        self.assertEqual(corner['hmin'], 0.0)  # ... ending at the left corner
        self.assertEqual(leds[36]['hmin'], 0.0)  # left edge, from the bottom up
        self.assertEqual(leds[36]['vmax'], 1.0)
        self.assertEqual(leds[79]['vmin'], 0.0)  # top edge starts left
        self.assertEqual(leds[201]['hmax'], 1.0)  # bottom-right half starts at the right corner
        for led in leds:
            self.assertTrue(0 <= led['hmin'] < led['hmax'] <= 1 and 0 <= led['vmin'] < led['vmax'] <= 1, led)

    def test_config_targets_wled_with_ddp(self):
        cfg = ambilight.hyperhdr_config({'wled': '10.60.0.10', 'port': 4048, 'edges': OWNER_EDGES, 'bottom_gap': 0.07})
        self.assertEqual(cfg['device']['type'], 'ddp')
        self.assertEqual(cfg['device']['host'], '10.60.0.10')


class CecTest(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(tvcec.key_for('TRAFFIC: ... key pressed: up (1) current(ff) duration(0)'), 'Up')
        self.assertEqual(tvcec.key_for('key pressed: root menu (9)'), 'XF86HomePage')
        self.assertIsNone(tvcec.key_for('key released: up (1)'))


class TvHomeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / 'tv.json').write_text(json.dumps({'apps': ['youtube', 'netflix'], 'jellyfin_url': None}))
        (d / 'mood.json').write_text(json.dumps(mood.from_palette('cyber', 2)))
        self.saved_env = dict(os.environ)
        os.environ.update(TVHOME_CONFIG=str(d / 'tv.json'), TVHOME_MOOD=str(d / 'mood.json'), HOME=str(d))
        import importlib
        import tvhome
        self.tv = importlib.reload(tvhome)
        self.launched = []
        self.tv.LAUNCHER.launch = lambda app: self.launched.append(app)
        self.tv.LAUNCHER.stop = lambda: self.launched.append('home')
        from http.server import ThreadingHTTPServer
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.tv.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.tmp.cleanup()

    def post(self, path, header=True):
        req = urllib.request.Request(self.base + path, method='POST', data=b'',
                                     headers={'X-TV-Home': '1'} if header else {})
        return urllib.request.urlopen(req, timeout=5).status

    def test_state_lists_chosen_apps_and_mood(self):
        st = json.loads(urllib.request.urlopen(self.base + '/state.json').read())
        self.assertEqual([a['id'] for a in st['apps']], ['youtube', 'netflix'])
        self.assertEqual(st['mood']['id'], 'cyber')
        self.assertIn(b'#32DBE8', urllib.request.urlopen(self.base + '/wallpaper.svg').read())
        self.assertIn(b'tv-home', urllib.request.urlopen(self.base + '/').read())

    def test_launch_needs_header_and_known_app(self):
        self.assertEqual(self.post('/launch/youtube'), 200)
        self.assertEqual(self.post('/home'), 200)
        self.assertEqual(self.launched, ['youtube', 'home'])
        for path, header in (('/launch/youtube', False), ('/launch/spotify', True), ('/launch/rm', True)):
            with self.subTest(path=path, header=header):
                with self.assertRaises(urllib.error.HTTPError):
                    self.post(path, header)
        self.assertEqual(self.launched, ['youtube', 'home'])

    def test_web_apps_get_own_profiles(self):
        argv = self.tv.app_argv('youtube')
        self.assertEqual(argv[:3], ['flatpak', 'run', 'org.mozilla.firefox'])
        self.assertEqual(argv[-1], 'https://www.youtube.com/tv')
        prefs = (Path(argv[argv.index('--profile') + 1]) / 'user.js').read_text()
        self.assertIn('general.useragent.override', prefs)
        self.assertIn('media.eme.enabled", true', prefs)
        self.assertNotIn('useragent', (Path(self.tv.app_argv('netflix')[5]) / 'user.js').read_text())


if __name__ == '__main__':
    unittest.main()

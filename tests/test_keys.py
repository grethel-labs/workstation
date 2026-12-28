"""The mirrored console gets the same free keys for the characters the US layout lacks (guest/ws-keys)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation.config import ConfigError, displaced_characters as displaced  # noqa: E402
from workstation.guest import guest_document  # noqa: E402

FREE = [8, 97, 103, 120, 132, 149, 154, 168, 178, 183, 184, 197, 202, 217, 219, 222, 230, 248]
# A stand-in for xmodmap: the keymap of each display is a file {keycode: [keysyms]}.
FAKE = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
names = {'adiaeresis': 0xe4, 'Adiaeresis': 0xc4, 'odiaeresis': 0xf6, 'Odiaeresis': 0xd6, 'udiaeresis': 0xfc,
         'Udiaeresis': 0xdc, 'ssharp': 0xdf, 'EuroSign': 0x20ac, 'section': 0xa7, 'degree': 0xb0}
path = Path(os.environ['FAKE_MAPS']) / os.environ['DISPLAY'].lstrip(':')
if not path.exists():
    sys.exit(1)
keys = json.loads(path.read_text())
if sys.argv[1] == '-pk':
    for code, syms in keys.items():
        print(f'    {code}    \t' + '\t'.join(f'0x{s:04x} (x)' for s in syms))
else:
    for expr in sys.argv[2::2]:
        left, right = expr.split(' = ')
        keys[left.split()[1]] = [int(w, 16) if w.startswith('0x') else names[w] for w in right.split()]
    with open(path.parent / 'log', 'a') as f:
        f.write('set\n')
    path.write_text(json.dumps(keys))
'''


class Keys(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / 'xmodmap').write_text(FAKE)
        (self.dir / 'xmodmap').chmod(0o755)
        for display in ('0', '10'):
            self.new_display(display)

    def tearDown(self):
        self.tmp.cleanup()

    def new_display(self, name):
        keys = {str(c): [] for c in FREE}
        keys['11'] = [ord('2'), ord('@')]
        (self.dir / name).write_text(json.dumps(keys))

    def run_keys(self, own='éèàçñêâîôûùµ', displays=(':10', ':0')):
        (self.dir / 'own').write_text(own)
        env = dict(os.environ, PATH=f'{self.dir}:{os.environ["PATH"]}', FAKE_MAPS=str(self.dir),
                   WS_KEYS_FILE=str(self.dir / 'own'))
        subprocess.run([sys.executable, str(ROOT / 'guest/ws-keys'), *displays], env=env, check=True)

    def keys(self, display):
        return {int(c): ''.join(chr(s) if s < 0x100 else {0x20ac: '€', 0x13bd: 'œ', 0x13bc: 'Œ'}[s] for s in v[:2])
                for c, v in json.loads((self.dir / display).read_text()).items() if v}

    def typed(self, display):
        return ''.join(self.keys(display).values())

    def test_umlauts_sharp_s_euro_and_at_stay(self):
        self.run_keys('œéèàçñêâîôûù')
        for display in ('0', '10'):
            for character in 'äöüÄÖÜß€§°@':
                self.assertIn(character, self.typed(display))
        self.assertEqual(self.keys('0')[11], '2@')

    def test_the_standard_set_is_the_same_on_both_screens(self):
        self.run_keys()
        self.assertEqual(self.keys('0'), self.keys('10'))
        for pair in ('éÉ', 'èÈ', 'àÀ', 'çÇ', 'ñÑ', 'êÊ', 'âÂ', 'îÎ', 'ôÔ', 'ûÛ', 'ùÙ', 'µµ'):
            self.assertIn(pair, self.keys('0').values())

    def test_running_again_changes_nothing(self):
        self.run_keys()
        (self.dir / 'log').unlink()
        self.run_keys()
        self.assertFalse((self.dir / 'log').exists())

    def test_a_session_that_starts_later_gets_the_same_keys(self):
        self.run_keys()
        before = self.keys('0')
        self.new_display('10')
        self.run_keys()
        self.assertEqual(self.keys('10'), before)
        self.assertEqual(self.keys('0'), before)

    def test_a_screen_that_does_not_answer_gets_nothing_extra_on_the_other(self):
        (self.dir / '0').unlink()
        self.run_keys()
        self.assertNotIn('é', self.typed('10'))
        self.assertIn('ä', self.typed('10'))  # the fixed keys need no agreement


class Setting(unittest.TestCase):
    def setUp(self):
        for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
            os.environ[name] = 'x-' + name

    def load(self, characters):
        data = json.loads(json.dumps(EXAMPLE))
        browser = data['workstations'][0].setdefault('browser', {'enabled': True, 'allowed_networks': ['10.0.0.0/24']})
        if characters is not None:
            browser['extra_characters'] = characters
        cfg = load_dict(data)
        return guest_document(cfg.workstations[0], cfg.provisioning)['browser']['mirror_keys']

    def test_the_standard_reaches_the_guest(self):
        self.assertEqual(self.load(None), 'éèàçñêâîôûùµ')

    def test_own_characters_come_first_and_push_out_the_end_of_the_standard(self):
        self.assertEqual(self.load('Åøéä'), 'åøéèàçñêâîôû')  # ä has its key already, é is standard too
        self.assertEqual(displaced('Åø'), 'ùµ')
        self.assertEqual(displaced(''), '')

    def test_more_than_there_are_free_keys_is_refused_with_the_number(self):
        with self.assertRaisesRegex(ConfigError, '13 characters need a key each, 12 are free'):
            self.load('åøæëïÿõòóìíúá'[:13])
        self.load('åÅ' + 'øæëïÿõòóìí')  # a letter and its capital share a key

    def test_what_the_browser_may_send_otherwise_is_refused_by_name(self):
        for bad in ('ł', 'a', ' ', '€x'):
            with self.assertRaisesRegex(ConfigError, 'extra_characters'):
                self.load(bad)


if __name__ == '__main__':
    unittest.main()

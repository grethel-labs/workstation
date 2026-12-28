"""The phone controls (guest/phone/ws-phone.js) use names inside KasmVNC's web client. A new client version may
rename them without anything failing, so they are looked up in the pinned package.

Needs that package: WS_KASM_DEB=/path/to/kasmvncserver.deb (the check workflow fetches it); skipped without.
"""
import hashlib
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEB = os.environ.get('WS_KASM_DEB')

spec = importlib.util.spec_from_file_location('ws_provision_client', ROOT / 'guest/provision.py')
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)
SCRIPT = (ROOT / 'guest/phone/ws-phone.js').read_text()


def element_ids() -> set[str]:
    return set(re.findall(r"'(noVNC_[A-Za-z0-9_]+)'", SCRIPT)) - {'noVNC_selected'}


def setting_names() -> set[str]:
    """What the script keeps and sets, and what the stream profiles set for the client."""
    kept = re.search(r'var KEPT = \[([^\]]*)\]', SCRIPT).group(1)
    names = set(re.findall(r"'([a-z_]+)'", kept))
    for quality in provision.STREAM_PROFILES:
        names |= set(provision.client_settings(quality))
    return names


class Names(unittest.TestCase):
    def test_the_names_are_found_in_the_script(self):
        """Without this the lookup below could pass by looking up nothing."""
        self.assertIn('noVNC_keyboardinput', element_ids())
        self.assertIn('noVNC_mouse_capture_elem', element_ids())
        self.assertLessEqual({'resize', 'view_clip', 'enable_ime', 'video_quality', 'framerate'}, setting_names())


@unittest.skipUnless(DEB, 'needs the pinned KasmVNC package (WS_KASM_DEB)')
class PinnedClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        subprocess.run(['dpkg-deb', '-x', DEB, cls.tmp.name], check=True)
        www = Path(cls.tmp.name) / provision.KASM_WWW.lstrip('/')
        cls.page = (www / 'index.html').read_text()
        cls.code = ''.join(f.read_text() for f in [*www.glob('assets/*.js'), *www.glob('*.bundle.js')])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_it_is_the_pinned_package(self):
        self.assertEqual(hashlib.sha256(Path(DEB).read_bytes()).hexdigest(), provision.PINS['kasmvnc']['sha256'])

    def test_every_element_the_controls_use_exists(self):
        for name in sorted(element_ids()):
            with self.subTest(name):
                self.assertTrue(f'id="{name}"' in self.page or re.search(rf'["\'`]{name}["\'`]', self.code),
                                f'{name} is not in the client')

    def test_every_setting_the_controls_write_is_read(self):
        for name in sorted(setting_names()):
            with self.subTest(name):
                self.assertRegex(self.code, rf'["\'`]{name}["\'`]')

    def test_what_marks_a_held_key_and_the_pointer(self):
        self.assertIn('noVNC_selected', self.code)
        self.assertIn('zIndex="65535"', self.code)  # how the controls find the client's pointer picture


if __name__ == '__main__':
    unittest.main()

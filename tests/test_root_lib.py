import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GUEST = Path(__file__).resolve().parents[1] / 'guest'


class RootLibTest(unittest.TestCase):
    """The console helper runs the root-owned copy of the guest program, away from the staged files."""

    def test_the_installed_copy_starts_on_its_own(self):
        # A module the program imports but install_lib does not copy stops every Moonlight entry.
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, WS_GUEST_ROOT=tmp, WS_GUEST_DRYRUN='1')
            install = 'import sys; sys.path.insert(0, sys.argv[1]); import provision; provision.install_lib()'
            subprocess.run([sys.executable, '-B', '-c', install, str(GUEST)], env=env, check=True)
            copy = Path(tmp) / 'usr/local/lib/workstation/provision.py'
            out = subprocess.run([sys.executable, '-B', str(copy), 'console', 'nobody', '--launch'],
                                 env=env, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertIn('may not hold the console', out.stdout)


if __name__ == '__main__':
    unittest.main()

"""systemd ends a run with SIGTERM (systemctl stop, shutting the machine down): the run has to give back what it
holds, the same way it does after Ctrl-C."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# bin/service as systemd starts it, with an operation that is told to stop while it holds something
SCRIPT = '''
import os, runpy, signal, sys, time
sys.path.insert(0, {root!r})
import workstation.cli

def operation():
    try:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(10)
        except Exception:
            print('swallowed', flush=True)
        print('went on', flush=True)
    finally:
        os.kill(os.getpid(), signal.SIGTERM)  # asked again while cleaning up
        time.sleep(0.2)
        print('gave back', flush=True)
    return 0

workstation.cli.main = operation
runpy.run_path({service!r}, run_name='__main__')
'''


class Stop(unittest.TestCase):
    def test_sigterm_lets_the_run_give_back_what_it_holds(self):
        script = SCRIPT.format(root=str(ROOT), service=str(ROOT / 'bin' / 'service'))
        done = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.split('\n')[:-1], ['gave back'])
        self.assertEqual(done.returncode, 143, done.stderr)

    def test_the_unit_waits_for_the_cleanup(self):
        unit = (ROOT / 'deploy' / 'ws-backup.service').read_text()
        self.assertIn('TimeoutStopSec=10min\n', unit)

    def test_a_wanted_stop_is_no_failure(self):
        unit = (ROOT / 'deploy' / 'ws-backup.service').read_text()
        self.assertIn('SuccessExitStatus=143\n', unit)


if __name__ == '__main__':
    unittest.main()

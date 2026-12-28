"""The backup's own restic calls against a real restic, with the reader's two programs: only the VM is missing."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'reader'))

import point  # noqa: E402
import run as runscript  # noqa: E402
from test_backup_repo import config, repo  # noqa: E402
from workstation import backup  # noqa: E402
from workstation.config import parse_config  # noqa: E402

RESTIC = shutil.which('restic')


class LocalReader:
    def __init__(self, base: Path) -> None:
        self.base = base

    def here(self, value: str) -> str:
        for name in ('/ws-meta', '/ws/'):
            if value.startswith(name):
                return str(self.base) + value
        return value

    def restic(self, args, password, timeout=0, sum=False):
        request = {'env': {'RESTIC_REPOSITORY': str(self.base / 'repo'), 'RESTIC_PASSWORD': password,
                           'RESTIC_CACHE_DIR': str(self.base / 'cache')}, 'files': {}, 'args': [self.here(a) for a in args],
                   **({'sum': True} if sum else {})}
        with mock.patch.object(runscript, 'RESTIC', RESTIC):
            return runscript.run(request, base=str(self.base / 'run'))

    def prepare_point(self, request):
        out = point.prepare(request, str(self.base / 'ws'), str(self.base / 'ws-meta'))
        lines = (self.base / 'ws-meta/exclude.txt').read_text()
        assert not lines or lines.startswith(str(self.base))
        return out


@unittest.skipUnless(RESTIC, 'restic is not installed')
class ResticRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            self.cfg = parse_config(config(repo()))
        self.ws = self.cfg.workstations[0]
        self.home = self.base / 'ws/home/anna'
        self.home.mkdir(parents=True)
        (self.home / 'work.txt').write_text('mine')
        (self.home / 'loadable.bin').write_bytes(b'x' * 1000)
        os.link(self.home / 'work.txt', self.home / 'hard')
        (self.home / 'soft').symlink_to('work.txt')
        (self.home / 'dangling').symlink_to('nowhere')
        os.mkfifo(self.home / 'pipe')
        (self.home / 'empty').mkdir()
        self.reader = LocalReader(self.base)
        self.assertEqual(self.reader.restic(['init'], 'pw')['code'], 0)

    def make(self):
        st = (self.home / 'loadable.bin').stat()
        report = {'excluded': [['/home/anna/loadable.bin', st.st_size, st.st_mtime_ns, 'loadable']]}
        return backup._restic_backup(self.cfg, self.ws, self.reader, 'pw', report, {'frozen': True, 'disks': ['home']})

    def test_a_complete_point_holds_every_file_but_the_verified_one(self):
        out = self.make()
        self.assertEqual((out['result'], out.get('error'), out['left_out']), ('complete', None, 1))
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            listed = backup.points(self.ws, self.reader)
        self.assertEqual([(p['id'], p['complete'], p['tags']) for p in listed], [(out['point'], True, ['complete'])])
        nodes = self.reader.restic(['ls', '--json', 'latest'], 'pw')['stdout'].splitlines()
        names = {json.loads(n).get('path', '').rsplit('/', 1)[-1] for n in nodes}
        self.assertLessEqual({'work.txt', 'hard', 'soft', 'dangling', 'pipe', 'empty', 'point.json', 'left-out.json'}, names)
        self.assertNotIn('loadable.bin', names)
        second = self.make()
        self.assertEqual(second['result'], 'complete')
        self.assertLess(second['added_bytes'], 20000)

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_a_file_restic_cannot_read_makes_the_point_incomplete(self):
        (self.home / 'locked').write_text('secret')
        (self.home / 'locked').chmod(0)
        out = self.make()
        self.assertEqual((out['result'], out['unreadable_count']), ('incomplete', 1))
        self.assertTrue(out['unreadable'][0].endswith('/home/anna/locked'))


if __name__ == '__main__':
    unittest.main()

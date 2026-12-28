"""reader/verify.py: does what was restored to the throwaway disk hold up? Real files, a real git and SQLite."""
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'reader'))

import verify  # noqa: E402


class Verify(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / 'ws/home/anna'
        self.home.mkdir(parents=True)

    def database(self, path, rows=2000):
        db = sqlite3.connect(path)
        db.execute('create table t(a integer primary key, b text)')
        db.execute('create index i on t(b)')
        db.executemany('insert into t(b) values (?)', [('x' * 100 + str(n),) for n in range(rows)])
        db.commit()
        db.close()

    def repository(self, path):
        env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        for args in (['init', '-q', str(path)], ['-C', str(path), 'commit', '-q', '--allow-empty', '-m', 'x']):
            subprocess.run(['git', *args], check=True, env=env)

    def sample(self):
        (self.home / 'a.txt').write_bytes(b'hello')
        return {'home/anna/a.txt': hashlib.sha256(b'hello').hexdigest()}

    def run_check(self, sample=None):
        return verify.check({'sample': self.sample() if sample is None else sample}, str(self.root / 'ws'))

    def test_everything_in_order(self):
        self.database(self.home / 'app.sqlite')
        self.repository(self.home / 'project')
        world = self.home / 'saves/My World'
        world.mkdir(parents=True)
        (world / 'level.dat').write_bytes(gzip.compress(b'\x0a\x00\x00\x00'))
        out = self.run_check()
        self.assertTrue(out['ok'], out)
        self.assertEqual({k: out[k]['checked'] for k in ('sample', 'sqlite', 'git', 'minecraft')},
                         {'sample': 1, 'sqlite': 1, 'git': 1, 'minecraft': 1})

    def test_a_changed_or_missing_sample_file(self):
        wanted = self.sample()
        wanted['home/anna/gone'] = '0' * 64
        (self.home / 'a.txt').write_bytes(b'other')
        out = verify.check({'sample': wanted}, str(self.root / 'ws'))
        self.assertFalse(out['ok'])
        self.assertEqual(out['sample']['bad'], ['/home/anna/a.txt', '/home/anna/gone'])

    def test_a_damaged_database_repository_and_world(self):
        self.database(self.home / 'app.sqlite')
        data = bytearray((self.home / 'app.sqlite').read_bytes())
        data[4096 * 3:4096 * 6] = b'\xff' * (4096 * 3)
        (self.home / 'app.sqlite').write_bytes(data)
        self.repository(self.home / 'project')
        objects = [p for p in (self.home / 'project/.git/objects').rglob('*') if p.is_file()]
        os.chmod(objects[0], 0o600)
        objects[0].write_bytes(b'broken')
        (self.home / 'world').mkdir()
        (self.home / 'world/level.dat').write_bytes(b'not gzip')
        out = self.run_check()
        self.assertFalse(out['ok'])
        self.assertEqual(out['sqlite']['bad'], ['/home/anna/app.sqlite'])
        self.assertEqual(out['git']['bad'], ['/home/anna/project/.git'])
        self.assertEqual(out['minecraft']['bad'], ['/home/anna/world/level.dat'])

    def test_links_are_not_followed_and_names_alone_prove_nothing(self):
        outside = self.root / 'outside.sqlite'
        outside.write_bytes(b'SQLite format 3\x00' + b'junk' * 100)
        (self.home / 'link.sqlite').symlink_to(outside)
        (self.home / 'notes.db').write_bytes(b'just text')
        out = self.run_check()
        self.assertEqual((out['ok'], out['sqlite']['checked']), (True, 0), out)

    def test_a_repositorys_own_configuration_runs_nothing(self):
        self.repository(self.home / 'project')
        mark = self.root / 'ran'
        with open(self.home / 'project/.git/config', 'a') as f:
            f.write(f'[core]\n\tfsmonitor = touch {mark}\n\thooksPath = {self.root}\n')
        self.assertTrue(self.run_check()['ok'])
        self.assertFalse(mark.exists())


if __name__ == '__main__':
    unittest.main()

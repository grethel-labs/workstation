"""What the reader does with a mounted snapshot before restic reads it: exclusions, facts, the sample."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'reader'))

import point  # noqa: E402

HOSTILE = ['plain.bin', 'star*.bin', 'what?.bin', 'class[1].bin', 'back\\slash', 'dollar$HOME', 'trailing space ',
           ' leading', '#hash', '!bang', 'tab\there', os.fsdecode(b'bad\xff\xfeutf8')]
NEIGHBOURS = ['starX.bin', 'whatX.bin', 'class1.bin', 'backslash', 'trailing space', 'bad']


def write(path: Path, data: bytes = b'x') -> list:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


class PointTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.ws = self.base / 'ws'
        self.meta = self.base / 'meta'

    def prepare(self, excluded, names=('home',), **more):
        return point.prepare({'disks': list(names), 'excluded': excluded, 'point': {'workstation': 'w'}, **more},
                             str(self.ws), str(self.meta))

    def excluded(self, name, reason='cache', data=b'x'):
        return [f'/home/anna/{name}', *write(self.ws / 'home/anna' / name, data), reason]

    def lines(self):
        return (self.meta / 'exclude.txt').read_bytes().split(b'\n')

    def test_only_a_file_that_is_still_as_the_stock_take_saw_it_is_left_out(self):
        same = self.excluded('same')
        changed = self.excluded('changed')
        write(self.ws / 'home/anna/changed', b'grown since')
        gone = ['/home/anna/gone', 1, 1, 'cache']
        link = self.ws / 'home/anna/link'
        link.symlink_to('same')
        out = self.prepare([same, changed, gone, ['/home/anna/link', 4, link.lstat().st_mtime_ns, 'cache']])
        self.assertEqual(out['left_out'], 1)
        self.assertEqual(out['backed_up_after_all'], 3)
        left = json.loads((self.meta / 'left-out.json').read_text())
        self.assertEqual(left, [['/home/anna/same', 1, 'cache']])

    def test_the_source_of_a_left_out_file_goes_into_the_point(self):
        source = ['ollama', 'https://registry.ollama.ai/v2/x', 'sha256', 'a' * 64]
        model = [*self.excluded('model', 'loadable'), source]
        self.prepare([model])
        self.assertEqual(json.loads((self.meta / 'left-out.json').read_text()),
                         [['/home/anna/model', 1, 'loadable', source]])

    def test_paths_outside_the_disks_are_never_excluded(self):
        write(self.base / 'secret', b'x')
        (self.ws / 'home').mkdir(parents=True)
        out = self.prepare([['/home/../../secret', 1, (self.base / 'secret').stat().st_mtime_ns, 'cache'],
                            ['/etc/hostname', 1, 1, 'cache']])
        self.assertEqual(out['left_out'], 0)

    def test_a_name_no_pattern_line_can_say_exactly_is_backed_up(self):
        out = self.prepare([self.excluded('two\nlines')])
        self.assertEqual((out['left_out'], out['backed_up_after_all']), (0, 1))

    def test_facts_owners_and_sample_of_what_will_be_read(self):
        write(self.ws / 'home/anna/a', b'aaaa')
        write(self.ws / 'home/anna/b', b'bb')
        cache = self.excluded('cache', data=b'c' * 100)
        (self.ws / 'home/anna/link').symlink_to('a')
        out = self.prepare([cache])
        self.assertEqual((out['files'], out['bytes']), (2, 6))  # regular files, as restic counts them
        kept = json.loads((self.meta / 'point.json').read_text())
        st = (self.ws / 'home/anna').stat()
        self.assertEqual(kept['owners'], {'home/anna': [st.st_uid, st.st_gid]})
        self.assertEqual(kept['sample'], {'home/anna/a': hashlib.sha256(b'aaaa').hexdigest(),
                                          'home/anna/b': hashlib.sha256(b'bb').hexdigest()})
        self.assertEqual(kept['workstation'], 'w')
        self.assertEqual(kept['files'], 2)

    @unittest.skipUnless(shutil.which('restic'), 'restic is not installed')
    def test_restic_leaves_out_exactly_the_verified_files_whatever_their_names(self):
        rows = [self.excluded(n) for n in HOSTILE]
        for n in NEIGHBOURS:
            write(self.ws / 'home/anna' / n)
        write(self.ws / 'home/anna/deep/**/*', b'x')
        out = self.prepare(rows)
        self.assertEqual(out['left_out'], len(HOSTILE))
        env = {**os.environ, 'RESTIC_PASSWORD': 'x', 'RESTIC_REPOSITORY': str(self.base / 'repo'),
               'RESTIC_CACHE_DIR': str(self.base / 'cache')}
        subprocess.run(['restic', 'init', '-q'], env=env, check=True, capture_output=True)
        done = subprocess.run(['restic', 'backup', '--json', '--quiet', '--exclude-file', str(self.meta / 'exclude.txt'),
                               str(self.ws / 'home')], env=env, check=True, capture_output=True)
        summary = json.loads(done.stdout.splitlines()[-1])
        listed = subprocess.run(['restic', 'ls', '--json', 'latest'], env=env, check=True, capture_output=True)
        nodes = [json.loads(x) for x in listed.stdout.splitlines()]
        files = sorted(n['path'].split('/home/anna/', 1)[1] for n in nodes if n.get('type') == 'file')
        self.assertEqual(files, sorted([*NEIGHBOURS, 'deep/**/*']))
        self.assertEqual(summary['total_files_processed'], out['files'])


if __name__ == '__main__':
    unittest.main()

"""The pieces a restore needs in the reader, the backup and the command line; and one round trip with real restic."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in ('', 'tests', 'reader', 'guest'):
    sys.path.insert(0, str(ROOT / folder))

import point  # noqa: E402
import restore as guest_restore  # noqa: E402
import run as runscript  # noqa: E402
from test_backup_repo import config, repo  # noqa: E402
from test_backup_restic import LocalReader  # noqa: E402
from workstation import apply as ops, backup, cli, reader, restore  # noqa: E402
from workstation.config import parse_config  # noqa: E402

RESTIC = shutil.which('restic')


class ReaderPartsTest(unittest.TestCase):
    def test_sums_of_a_recursive_listing_instead_of_the_listing(self):
        lines = [{'struct_type': 'snapshot'}, {'type': 'dir', 'path': '/ws/home/a'}, {'type': 'file', 'path': '/x', 'size': 5},
                 {'type': 'file', 'path': '/empty'}, {'type': 'symlink', 'path': '/l'}]

        def fake(argv, env, **kw):
            return type('P', (), {'returncode': 0, 'stdout': '\n'.join(map(json.dumps, lines)), 'stderr': ''})()
        with tempfile.TemporaryDirectory() as tmp:
            out = runscript.run({'env': {}, 'files': {}, 'args': [], 'sum': True}, base=tmp, call=fake)
        self.assertEqual((out['files'], out['bytes'], out['stdout']), (2, 5, ''))

    def test_the_include_file_names_exactly_the_wanted_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            point.include(['/ws/home/a*b', '/ws/home/$x'], tmp)
            self.assertEqual(Path(tmp, 'include.txt').read_bytes(), b'/ws/home/a\\*b\n/ws/home/$$x\n')

    def test_the_transfer_disk_is_formatted_and_mounted_and_given_back(self):
        commands = []

        class Runner:
            def run(self, command, stdin=None, timeout=0):
                commands.append((command, stdin))
                if command[0] == 'lsblk':
                    return json.dumps({'blockdevices': [{'path': '/dev/sdf', 'serial': 'ws-restore'}]})
                return ''
        session = reader.Session(Runner(), None, 'ws-reader-' + '0' * 32)
        session.transfer(['/ws/home/a'])
        session.unmount()
        lines = [' '.join(c) for c, _ in commands]
        self.assertIn('sudo mkfs.ext4 -q -F /dev/sdf', lines)
        self.assertIn('sudo mount -m -o nosuid,nodev,noexec /dev/sdf /transfer', lines)
        self.assertEqual(lines[-1], 'sudo umount /transfer')
        self.assertEqual(json.loads(commands[-2][1]), {'include': ['/ws/home/a']})


class BackupPartsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            self.cfg = parse_config(config(repo()))
        self.ws = self.cfg.workstations[0]

    def test_a_refused_second_call_leaves_the_record_of_the_running_one(self):
        record = self.state / f'backup-{self.ws.name}.json'
        record.write_text(json.dumps({'result': 'running', 'time': 't'}))

        @contextlib.contextmanager
        def busy(cfg, pve, ws, state, leftovers=None):
            raise reader.ReaderError('another run is using the reader VM')
            yield

        pve = mock.Mock()
        pve.storages.return_value = [{'storage': 'local-lvm', 'type': 'lvmthin', 'vgname': 'p', 'thinpool': 'd'}]
        pve.thin_pools.return_value = [{'vg': 'p', 'lv': 'd', 'used': 1, 'lv_size': 100, 'metadata_used': 1, 'metadata_size': 100}]
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}), reader.lock(self.state), \
                self.assertRaises(reader.ReaderError):
            backup.run(self.cfg, pve, None, self.ws, None, self.state, open_session=busy)
        self.assertEqual(json.loads(record.read_text()), {'result': 'running', 'time': 't'})

    def test_health_names_a_restore_that_did_not_finish(self):
        (self.state / f'restore-{self.ws.name}.json').write_text(json.dumps({'result': 'running', 'time': 't'}))
        pve = mock.Mock()
        pve.vm.return_value = {'status': 'stopped'}
        pve.snapshots.return_value = []
        cfg, _ = ops.scoped(self.cfg, self.ws.name)
        st = ops.status(cfg, pve, None, None, False, state=self.state)
        self.assertTrue([p for p in ops.health_problems(cfg, st) if 'restore did not finish' in p])


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump(config(repo()), f)
            f.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}), \
                    mock.patch('workstation.restore.run', lambda *a, **kw: {'point': 'p', 'kw': sorted(k for k in kw if kw[k] is True)}), \
                    mock.patch('workstation.restore.undo', lambda *a: {'undone': ['/x']}):
                name = parse_config(config(repo())).workstations[0].name
                code = cli.main(['restore', '--config', f.name, '--format', 'json', *[x.replace('NAME', name) for x in argv]],
                                factories=lambda cfg: (None, mock.Mock(), lambda ws: None))
        return code, json.loads(out.getvalue())

    def test_restore_needs_one_workstation_what_and_yes(self):
        for argv in (['--what', 'all', '--yes'], ['--only', 'NAME', '--yes'], ['--only', 'NAME', '--what', 'all']):
            with self.subTest(argv):
                self.assertEqual(self.run_cli(*argv)[0], 2)

    def test_restore_beside_and_undo(self):
        code, out = self.run_cli('--only', 'NAME', '--what', 'all', '--yes')
        self.assertEqual((code, out['result'], out['kw']), (0, 'restored', []))
        code, out = self.run_cli('--only', 'NAME', '--what', 'user:anna', '--beside')
        self.assertEqual((code, out['kw']), (0, ['beside']))
        code, out = self.run_cli('--only', 'NAME', '--undo')
        self.assertEqual((code, out['result'], out['undone']), (0, 'restored', ['/x']))


@unittest.skipUnless(RESTIC, 'restic is not installed')
class RoundTripTest(unittest.TestCase):
    """Back up a tree, change it, restore it through the same programs the reader and the guest run."""

    def test_a_person_comes_back_exactly_and_the_changed_tree_stays_beside(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            anna = base / 'ws/home/anna'
            (anna / 'docs').mkdir(parents=True)
            for name in ('work', 'star*', 'two\nlines', os.fsdecode(b'bad\xff')):
                (anna / 'docs' / name).write_text(name, errors='surrogateescape')
            os.link(anna / 'docs/work', anna / 'docs/hard')
            (anna / 'soft').symlink_to('docs/work')
            (base / 'ws/home/anna2').mkdir()
            (base / 'ws/home/anna2/other').write_text('not asked for')
            local = LocalReader(base)
            local.restic(['init'], 'pw')
            self.assertEqual(local.restic(['backup', str(base / 'ws/home')], 'pw')['code'], 0)
            total = local.restic(['ls', '--json', '--recursive', 'latest', str(base / 'ws/home/anna')], 'pw', sum=True)
            point.include([str(base / 'ws/home/anna')], str(base / 'ws-meta'))
            done = local.restic(['restore', 'latest', '--target', str(base / 'transfer'), '--sparse',
                                 '--include-file', str(base / 'ws-meta/include.txt')], 'pw')
            self.assertEqual(done['code'], 0, done['stderr'])
            restored = Path(f'{base}/transfer{base}/ws')
            guest = base / 'guest'
            (guest / 'home/anna').mkdir(parents=True)
            (guest / 'home/anna/today').write_text('t')
            out = guest_restore.apply({'items': ['/home/anna'], 'stamp': '20261228-000000', 'expect': total},
                                      str(restored), str(base / 'journal'), base=str(guest))
            now = guest / 'home/anna'
            self.assertEqual(sorted(os.listdir(os.fsencode(now / 'docs'))), sorted(os.listdir(os.fsencode(anna / 'docs'))))
            self.assertEqual((now / 'docs/work').stat().st_ino, (now / 'docs/hard').stat().st_ino)
            self.assertEqual(os.readlink(now / 'soft'), 'docs/work')
            self.assertFalse((guest / 'home/anna2').exists())
            self.assertEqual((guest / 'home/anna.before-restore-20261228-000000/today').read_text(), 't')
            self.assertEqual(out['restored'], ['/home/anna'])


if __name__ == '__main__':
    unittest.main()

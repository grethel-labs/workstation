"""The restore test: newest complete point, a throwaway disk in the reader, checks, and the disk is gone again."""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_backup_repo import config, repo
from test_restore_run import POINTS, Pve
from workstation import verify
from workstation.backup import points as list_points
from workstation.config import parse_config
from workstation.reader import Session as ReaderSession

SAMPLE = {'home/anna/a.txt': 'aa', 'home/anna/two\nlines': 'bb'}
CHECKED = {'ok': True, 'sample': {'checked': 1, 'bad': []}, 'sqlite': {'checked': 2, 'bad': []},
           'git': {'checked': 0, 'bad': []}, 'minecraft': {'checked': 0, 'bad': []}}


class Session:
    def __init__(self, log, size=3 * 1024 ** 3, checked=CHECKED, restic_code=0, document=None):
        self.log, self.size, self.checked, self.code = log, size, checked, restic_code
        self.document = {'disks': ['home', 'workspace'], 'sample': SAMPLE, 'files': 3, **(document or {})}
        self.included = self.request = None

    def restic(self, args, password, timeout=0, **kw):
        if args[0] == 'snapshots':
            return {'code': 0, 'stderr': '', 'stdout': json.dumps(
                [{'short_id': p['id'], 'time': p['time'], 'tags': p['tags'], 'hostname': 'ws-games'} for p in POINTS])}
        if args[0] == 'ls':
            sample = not any(a == '/ws/home' for a in args)
            return {'code': 0, 'stderr': '', 'stdout': '', 'files': 1 if sample else 3,
                    'bytes': 5 if sample else self.size}
        if args[0] == 'dump':
            return {'code': 0, 'stderr': '', 'stdout': json.dumps(self.document)}
        self.log.append(f'restic {args[0]}')
        return {'code': self.code, 'stderr': 'broken', 'stdout': ''}

    def transfer(self, includes):
        self.included = includes
        self.log.append('mount transfer')

    def verify(self, request):
        self.request = request
        self.log.append('verify')
        return self.checked

    def unmount(self):
        self.log.append('unmount')


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = parse_config(config(repo()))
        self.ws = self.cfg.workstations[0]
        self.log = []

    def run_test(self, session=None, pve=None, **kw):
        session = session or Session(self.log)

        @contextlib.contextmanager
        def open_session(cfg, pve, ws, state, leftovers=None):
            if leftovers:
                leftovers()
            yield session
        return verify.run(self.cfg, pve or Pve(self.log), self.ws, self.state, open_session=open_session, **kw)

    def kept(self):
        return verify.record(self.state, self.ws.name)

    def test_a_point_with_files_but_no_sample_checked_is_not_proven(self):
        nothing = {**CHECKED, **{k: {'checked': 0, 'bad': []} for k in ('sample', 'sqlite', 'git', 'minecraft')}}
        out = self.run_test(Session(self.log, checked=nothing, document={'sample': {}}))
        self.assertEqual(out['result'], 'failed')
        self.assertIn('no file of the sample was checked', out['error'])
        self.assertEqual(self.kept()['tested'], {})

    def test_an_empty_point_is_said_to_be_empty_and_is_not_tested(self):
        nothing = {**CHECKED, 'sample': {'checked': 0, 'bad': []}, 'sqlite': {'checked': 0, 'bad': []}}
        out = self.run_test(Session(self.log, checked=nothing, document={'sample': {}, 'files': 0}))
        self.assertEqual(out['result'], 'empty')
        self.assertEqual((self.kept()['tested'], self.kept()['passed']), ({}, None))

    def test_a_run_that_breaks_keeps_the_last_passed_time(self):
        passed = self.run_test()['time']
        with self.assertRaises(Exception):
            self.run_test(Session(self.log, restic_code=1))
        self.assertEqual((self.kept()['result'], self.kept()['passed']), ('failed', passed))

    def test_the_newest_complete_point_goes_to_a_throwaway_disk_and_is_checked(self):
        session = Session(self.log)
        out = self.run_test(session)
        self.assertEqual(self.log, ['new disk 9700 local-lvm:5,serial=ws-restore', 'mount transfer', 'restic restore',
                                    'verify', 'unmount', 'unplug 9700', 'delete disk 9700'])
        self.assertEqual(session.included, ['/ws/home', '/ws/workspace'])
        self.assertEqual(session.request, {'sample': {'home/anna/a.txt': 'aa'}})
        self.assertEqual((out['result'], out['sample_only'], out['sqlite']['checked']), ('ok', False, 2))
        newest = 'bbbb2222'  # not the newer safety copy of a restore
        self.assertEqual(out['point'], newest)
        self.assertEqual(list(self.kept()['tested']), [newest])

    def test_without_room_for_all_of_it_only_the_sample_and_it_says_so(self):
        session = Session(self.log, size=90 * 1024 ** 3)
        out = self.run_test(session)
        self.assertEqual(session.included, ['/ws/home/anna/a.txt'])
        self.assertEqual((out['result'], out['sample_only']), ('ok', True))
        self.assertTrue(self.kept()['tested'][out['point']]['sample_only'])

    def test_a_failed_check_is_kept_and_the_point_is_not_tested(self):
        bad = {**CHECKED, 'ok': False, 'sqlite': {'checked': 2, 'bad': ['/home/anna/app.db']}}
        out = self.run_test(Session(self.log, checked=bad))
        self.assertEqual(out['result'], 'failed')
        self.assertIn('/home/anna/app.db', out['error'])
        self.assertEqual((self.kept()['result'], self.kept()['tested']), ('failed', {}))

    def test_a_restore_that_fails_leaves_no_disk_behind(self):
        with self.assertRaises(Exception):
            self.run_test(Session(self.log, restic_code=1))
        self.assertEqual(self.log[-2:], ['unplug 9700', 'delete disk 9700'])
        self.assertEqual(self.kept()['result'], 'failed')

    def test_points_say_which_were_tested(self):
        out = self.run_test()
        listed = verify.mark(list_points(self.ws, Session(self.log)), self.state, self.ws.name)
        self.assertEqual([p['id'] for p in listed if 'tested' in p], [out['point']])


class ReaderSide(unittest.TestCase):
    def test_the_checks_run_without_root_on_the_restored_files(self):
        calls = []

        class Runner:
            def run(self, argv, stdin=None, timeout=600):
                calls.append((argv, stdin))
                return '{"ok": true}\n'
        out = ReaderSession(Runner(), None, 'ws-reader-0').verify({'sample': {}})
        self.assertEqual(out, {'ok': True})
        self.assertEqual(calls[0][0][:4], ['sudo', 'chown', '-R', '-h'])
        self.assertEqual(calls[-1][0][:2], ['sudo', 'setpriv'])
        self.assertIn('--reuid=nobody', calls[-1][0])
        self.assertEqual(json.loads(calls[-1][1]), {'sample': {}})


if __name__ == '__main__':
    unittest.main()

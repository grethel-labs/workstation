"""One backup run: stock-take, snapshot, restic, the point's state, the thin pool, and who cleans up after whom."""
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'guest'))

import stocktake  # noqa: E402
from test_backup_repo import config, repo  # noqa: E402
from workstation import apply as ops, backup, reader, snapshot, watch  # noqa: E402
from workstation.config import parse_config  # noqa: E402
from workstation.proxmox import PveError  # noqa: E402
from workstation.ssh import RemoteError  # noqa: E402

NAME = 'ws-backup-0123456789abcdef'
GIB = 1024 ** 3


class Pve:
    def __init__(self, data=20, metadata=1, status='running', pool_type='lvmthin'):
        self.use, self.status, self.pool_type = [data, metadata], status, pool_type
        self.shut = threading.Event()

    def vm(self, vmid):
        return {'status': self.status}

    def storages(self):
        return [{'storage': 'local', 'type': 'dir'},
                {'storage': 'local-lvm', 'type': self.pool_type, 'vgname': 'pve', 'thinpool': 'data'}]

    def thin_pools(self):
        data, metadata = self.use
        return [{'vg': 'other', 'lv': 'data', 'used': 99, 'lv_size': 100, 'metadata_used': 99, 'metadata_size': 100},
                {'vg': 'pve', 'lv': 'data', 'used': data, 'lv_size': 100, 'metadata_used': metadata, 'metadata_size': 100}]

    def shutdown(self, vmid, timeout=0):
        self.shut.set()


class Guest:
    def __init__(self):
        self.requests = []

    def stocktake(self, request):
        self.requests.append(request)
        return {'people': {'anna': {'totals': {}}}, 'not_looked_at': [],
                'excluded': [['/home/anna/.cache/x', 3, 4, 'cache']]}


class Session:
    snapshot_name, state = NAME, None

    def __init__(self, code=0, processed=10 + 3, exists=0, unreadable=(), work=None):
        self.calls, self.requests = [], []
        self.code, self.processed, self.exists, self.unreadable, self.work = code, processed, exists, list(unreadable), work

    def restic(self, args, password, timeout=0):
        self.calls.append(args)
        if args[0] == 'cat':
            return {'code': self.exists, 'stdout': '', 'stderr': 'no repository'}
        if args[0] == 'backup':
            if self.work:
                self.work()
            summary = {'message_type': 'summary', 'snapshot_id': 'abcdef0123', 'total_files_processed': self.processed,
                       'data_added': 5, 'total_bytes_processed': 100}
            return {'code': self.code, 'stdout': json.dumps(summary) + '\n', 'stderr': '',
                    **({'unreadable': self.unreadable, 'unreadable_count': len(self.unreadable)} if self.unreadable else {})}
        if args[0] == 'stats':
            return {'code': 0, 'stderr': '', 'stdout': '{"total_size": 4096}'}
        if args[0] == 'snapshots':
            return {'code': 0, 'stderr': '', 'stdout': json.dumps(
                [{'short_id': 'fedcba98', 'time': '2026-01-01T00:00:00Z', 'hostname': 'ws-games', 'tags': ['complete']}])}
        return {'code': 0, 'stdout': '', 'stderr': ''}

    def prepare_point(self, request):
        self.requests.append(request)
        return {'files': 10, 'bytes': 100, 'left_out': 1, 'backed_up_after_all': 0}


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        with mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'}):
            self.cfg = parse_config(config(repo()))
        env = mock.patch.dict('os.environ', {'WS_REPO_PW': 'pw'})
        env.start()
        self.addCleanup(env.stop)
        self.ws = self.cfg.workstations[0]
        self.log = []

    def run_backup(self, pve=None, session=None, guest=None, **kw):
        session = session or Session()

        @contextlib.contextmanager
        def disks(cfg, pve, host, ws, session, guest):
            self.log.append('snapshot')
            try:
                yield {'snapshot': NAME, 'frozen': True, 'disks': ['home', 'workspace']}
            finally:
                self.log.append('released')

        @contextlib.contextmanager
        def open_session(cfg, pve, ws, state, leftovers=None):
            self.log.append('reader')
            yield session
        return backup.run(self.cfg, pve or Pve(), None, self.ws, guest or Guest(), self.state,
                          open_session=open_session, disks=disks, **kw)

    def kept(self):
        return json.loads((self.state / f'backup-{self.ws.name}.json').read_text())

    def test_a_complete_run(self):
        session, guest = Session(), Guest()
        out = self.run_backup(session=session, guest=guest)
        self.assertEqual((out['result'], out['point'], out['files'], out['left_out'], out['frozen']),
                         ('complete', 'fedcba98', 10, 1, True))
        self.assertTrue(guest.requests[0]['full'])
        self.assertEqual(self.log, ['reader', 'snapshot', 'released'])
        self.assertEqual(session.requests[0]['excluded'], [['/home/anna/.cache/x', 3, 4, 'cache']])
        self.assertEqual(session.requests[0]['disks'], ['home', 'workspace'])
        point = session.requests[0]['point']
        self.assertEqual((point['workstation'], point['frozen']), (self.ws.name, True))
        self.assertNotIn('excluded', point['stocktake'])
        self.assertNotIn('password', json.dumps(point))
        made = next(c for c in session.calls if c[0] == 'backup')
        self.assertIn('--ignore-inode', made)
        self.assertEqual(made[made.index('--host') + 1], self.ws.name)
        self.assertEqual(made[made.index('--tag') + 1], 'pending')
        self.assertEqual(made[-3:], ['/ws-meta', '/ws/home', '/ws/workspace'])
        self.assertIn(['tag', '--add', 'complete', '--remove', 'pending', 'abcdef0123'], session.calls)
        self.assertLess(session.calls.index(['unlock']), session.calls.index(made))
        self.assertEqual(self.kept()['result'], 'complete')

    def test_a_scheduled_run_counts_the_points_and_the_size_of_the_repository(self):
        session = Session()
        out = self.run_backup(session=session, tags=('scheduled',))
        self.assertEqual((out['scheduled_points'], out['over_rules'], out['repository_bytes']), (0, 0, 4096))
        self.assertEqual(out['point'], 'fedcba98')
        self.assertNotIn('repository_bytes', self.run_backup(session=Session()))

    def test_unreadable_files_make_the_point_incomplete_and_are_named(self):
        session = Session(code=3, unreadable=['/ws/home/anna/broken'])
        out = self.run_backup(session=session)
        self.assertEqual((out['result'], out['unreadable'], out['unreadable_count']), ('incomplete', ['/home/anna/broken'], 1))
        self.assertIn(['tag', '--add', 'incomplete', '--remove', 'pending', 'abcdef0123'], session.calls)

    def test_fewer_files_read_than_the_snapshot_holds_is_incomplete(self):
        self.assertEqual(self.run_backup(session=Session(processed=7))['result'], 'incomplete')

    def test_a_failed_run_is_kept_for_health_with_the_last_complete_one(self):
        first = self.run_backup()
        with self.assertRaises(backup.BackupError):
            self.run_backup(session=Session(code=1))
        kept = self.kept()
        self.assertEqual((kept['result'], kept['last_complete']), ('failed', first['time']))
        self.assertEqual(self.log[-1], 'released')

    def test_a_missing_repository_fails_before_any_snapshot(self):
        with self.assertRaisesRegex(backup.BackupError, 'create-repository'):
            self.run_backup(session=Session(exists=10))
        self.assertNotIn('snapshot', self.log)

    def test_a_stopped_vm_uses_the_last_stock_take_and_is_not_asked(self):
        self.run_backup()
        guest, session = Guest(), Session()
        self.run_backup(pve=Pve(status='stopped'), guest=guest, session=session)
        self.assertEqual(guest.requests, [])
        self.assertEqual(session.requests[0]['excluded'], [['/home/anna/.cache/x', 3, 4, 'cache']])

    def test_a_full_thin_pool_refuses_data_and_metadata(self):
        for use in ({'data': 86}, {'metadata': 86}):
            with self.subTest(use), self.assertRaisesRegex(backup.BackupError, 'thin pool'):
                self.run_backup(pve=Pve(**use))
            self.assertNotIn('snapshot', self.log)

    def test_only_lvm_thin_can_be_backed_up(self):
        with self.assertRaisesRegex(backup.BackupError, 'LVM-thin'):
            self.run_backup(pve=Pve(pool_type='zfspool'))

    def test_a_pool_that_fills_during_the_run_aborts_it_and_releases_the_snapshot(self):
        for index in (0, 1):
            pve = Pve()

            def work():
                pve.use[index] = 91
                if not pve.shut.wait(10):
                    raise AssertionError('the reader was not stopped')
                raise RemoteError('connection closed')
            with self.subTest(index), self.assertRaisesRegex(backup.BackupError, 'aborted'):
                self.run_backup(pve=pve, session=Session(work=work), poll=0.01)
            self.assertEqual(self.log[-1], 'released')

    def test_a_pool_that_cannot_be_asked_any_more_aborts_too(self):
        pve = Pve()

        def work():
            pve.thin_pools = mock.Mock(side_effect=PveError('no answer'))
            pve.shut.wait(10)
            raise RemoteError('connection closed')
        with self.assertRaisesRegex(backup.BackupError, 'aborted'):
            self.run_backup(pve=pve, session=Session(work=work), poll=0.01)

    def test_points_say_whether_they_are_complete(self):
        self.assertEqual(backup.points(self.ws, Session()), [{'id': 'fedcba98', 'time': '2026-01-01T00:00:00Z', 'tags': ['complete'], 'complete': True}])

    def test_a_run_that_died_is_unfinished_one_that_still_runs_is_not(self):
        seen = []

        def work():
            seen.append(self.kept()['result'])
        self.run_backup(session=Session(work=work))
        self.assertEqual(seen, ['running'])
        (self.state / f'backup-{self.ws.name}.json').write_text(json.dumps({'result': 'running', 'time': 't'}))
        self.assertEqual(backup.last_run(self.state, self.ws.name)['result'], 'unfinished')
        with reader.lock(self.state):
            self.assertEqual(backup.last_run(self.state, self.ws.name)['result'], 'running')
        pve = Pve(status='stopped')
        pve.snapshots = lambda vmid: []
        cfg, _ = ops.scoped(self.cfg, self.ws.name)
        st = ops.status(cfg, pve, None, None, False, state=self.state)
        self.assertTrue([p for p in ops.health_problems(cfg, st) if 'did not finish' in p])

    def test_health_names_a_run_that_did_not_end_well(self):
        pve = Pve(status='stopped')
        pve.snapshots = lambda vmid: []
        cfg, _ = ops.scoped(self.cfg, self.ws.name)
        for record, words in (({'result': 'failed', 'error': 'boom'}, 'failed: boom'),
                              ({'result': 'incomplete', 'unreadable_count': 2}, 'incomplete')):
            (self.state / f'backup-{self.ws.name}.json').write_text(json.dumps(record))
            st = ops.status(cfg, pve, None, None, False, state=self.state)
            self.assertTrue([p for p in ops.health_problems(cfg, st) if words in p], words)


class CollectTest(unittest.TestCase):
    def test_the_list_of_single_files_only_for_the_backup(self):
        report = {'people': {}, 'not_looked_at': [], 'excluded': [['/home/a/x', 1, 2, 'cache']]}
        for request, there in (({}, False), ({'full': True}, True)):
            out = io.StringIO()
            with mock.patch.object(stocktake, 'collect', lambda doc: dict(report)), \
                    mock.patch('sys.stdin', io.StringIO(json.dumps(request))), mock.patch('sys.stdout', out), \
                    mock.patch('os.fstat', lambda fd: mock.Mock(st_mode=0)):
                stocktake.main(['collect'])
            self.assertEqual('excluded' in json.loads(out.getvalue()), there)


class Stdin(io.StringIO):
    pass


class FollowTest(unittest.TestCase):
    def follow(self, line, held=0, recover=None, cleanup=None):
        log, left = [], [held]

        @contextlib.contextmanager
        def hold():
            if left[0]:
                left[0] -= 1
                log.append('held')
                raise BlockingIOError
            log.append('lock')
            yield
            log.append('unlock')
        answers = list(recover or [{'recovered': True}])

        def do_recover():
            log.append('recover')
            return answers.pop(0) if answers else {'recovered': False, 'reason': 'not locked by a snapshot'}
        failures = list(cleanup or [])

        def do_cleanup():
            log.append('cleanup')
            if failures:
                raise failures.pop(0)
        watch.follow(Stdin(line), do_recover, do_cleanup, hold, lambda s: None)
        return log

    def test_done_leaves_everything_alone(self):
        self.assertEqual(self.follow('done\n'), [])

    def test_nothing_is_touched_while_a_run_holds_the_reader(self):
        self.assertEqual(self.follow('', held=500),
                         ['held'] * 500 + ['lock', 'recover', 'cleanup', 'unlock'])

    def test_cleaning_up_is_tried_again(self):
        self.assertEqual(self.follow('', cleanup=[PveError('busy')]), ['lock', 'recover', 'cleanup', 'cleanup', 'unlock'])


class TidyPve:
    def __init__(self, names, reader_status='running', description='owner me'):
        self.names, self.log = list(names), []
        self.status, self.description = reader_status, description
        self.disks = {}

    def vm(self, vmid):
        return {'status': self.status}

    def vm_config(self, vmid):
        return {'description': self.description, 'tags': 'ws-reader', **self.disks}

    def set_config(self, vmid, delete):
        self.log.append(f'delete disk {delete}')
        self.disks.pop(delete, None)

    def snapshots(self, vmid):
        return [{'name': n} for n in self.names]

    def shutdown(self, vmid, timeout=0):
        self.log.append('reader off')
        self.status = 'stopped'

    def delete_snapshot(self, vmid, name):
        self.log.append(f'delete {name}')
        self.names.remove(name)


class TidyTest(unittest.TestCase):
    def tidy(self, pve):
        cfg = parse_config(config(repo()))
        host = mock.Mock()
        host.snap_detach.side_effect = lambda vmid: pve.log.append('detach')
        watch.tidy(cfg, pve, host, cfg.workstations[0], NAME, 'me')
        return pve.log

    def test_what_a_dead_run_left_goes_at_once(self):
        self.assertEqual(self.tidy(TidyPve([NAME])), ['reader off', 'detach', f'delete {NAME}'])

    def test_the_readers_system_disk_goes_as_after_every_run(self):
        pve = TidyPve([NAME])
        pve.disks = {'scsi0': 'local-lvm:vm-9700-disk-1'}
        self.assertEqual(self.tidy(pve), ['reader off', 'detach', 'delete disk scsi0', f'delete {NAME}'])

    def test_nothing_to_do_without_its_snapshot(self):
        self.assertEqual(self.tidy(TidyPve([])), [])

    def test_the_reader_of_another_caller_stays(self):
        self.assertEqual(self.tidy(TidyPve([NAME], description='owner other')), [f'delete {NAME}'])


if __name__ == '__main__':
    unittest.main()

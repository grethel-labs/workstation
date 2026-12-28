"""Creating a repository and listing its points: the password is made only for an empty repository."""
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_backup_repo import BAO, config, repo  # noqa: E402
from workstation import backup, cli  # noqa: E402
from workstation.config import ConfigError, SecretMissing, parse_config  # noqa: E402


class FakeSession:
    """A repository as restic answers for it: empty, or locked with a password."""

    def __init__(self, password=None, snapshots=()):
        self.password, self.snapshots, self.calls = password, list(snapshots), []

    def restic(self, args, password, timeout=0):
        self.calls.append((args[0], password))
        if args[0] == 'init':
            self.password = password
            return {'code': 0, 'stdout': '', 'stderr': ''}
        if self.password is None:
            return {'code': 10, 'stdout': '', 'stderr': 'repository does not exist'}
        if password != self.password:
            return {'code': 12, 'stdout': '', 'stderr': 'wrong password'}
        return {'code': 0, 'stdout': json.dumps(self.snapshots) if args[0] == 'snapshots' else '{}', 'stderr': ''}


class Store:
    """OpenBao's two calls."""

    def __init__(self, value=None):
        self.value, self.writes = value, []

    def read(self, bao, ref):
        if self.value is None:
            raise SecretMissing('no such secret')
        return self.value

    def write(self, bao, ref, value):
        self.writes.append(value)
        self.value = value


def bao_workstation():
    cfg = parse_config(config({'url': 'rest:https://backup.example/ws'}, bao=True))
    return cfg.workstations[0]


class CreateTest(unittest.TestCase):
    def create(self, session, store):
        with mock.patch('workstation.openbao.read_secret', store.read), \
                mock.patch('workstation.openbao.write_secret_field', store.write):
            return backup.create_repository(bao_workstation(), session)

    def test_empty_repository_without_password_gets_one_kept_before_it_is_used(self):
        session, store = FakeSession(), Store()
        self.assertEqual(self.create(session, store), {'repository': 'created', 'password': 'made and kept in OpenBao'})
        self.assertEqual(store.writes, [session.password])
        self.assertGreaterEqual(len(session.password), 32)

    def test_a_password_is_never_made_for_a_repository_that_holds_something(self):
        store = Store()
        with self.assertRaises(backup.BackupError):
            self.create(FakeSession(password='someone-else'), store)
        self.assertEqual(store.writes, [])

    def test_an_existing_password_is_used_and_never_written(self):
        for session, result in ((FakeSession(), 'created'), (FakeSession(password='kept'), 'exists already')):
            store = Store('kept')
            self.assertEqual(self.create(session, store)['repository'], result)
            self.assertEqual(store.writes, [])

    def test_another_password_than_the_repositorys_is_an_error(self):
        session = FakeSession(password='other')
        with self.assertRaises(backup.BackupError):
            self.create(session, Store('kept'))
        self.assertNotIn('init', [c[0] for c in session.calls])

    def test_a_store_that_cannot_be_read_makes_nothing(self):
        session, store = FakeSession(), Store()
        store.read = mock.Mock(side_effect=ConfigError('OpenBao GET x: HTTP 403'))
        with self.assertRaises(ConfigError):
            self.create(session, store)
        self.assertEqual((store.writes, session.calls), ([], []))


class PointsTest(unittest.TestCase):
    def setUp(self):
        os.environ['WS_REPO_PW'] = 'pw'
        self.addCleanup(os.environ.pop, 'WS_REPO_PW')
        self.ws = parse_config(config(repo())).workstations[0]

    def test_points_of_this_workstation_newest_last(self):
        session = FakeSession('pw', [
            {'short_id': 'bbbb', 'time': '2026-12-02T01:00:00Z', 'hostname': self.ws.name, 'tags': ['tested']},
            {'short_id': 'aaaa', 'time': '2026-12-01T01:00:00Z', 'hostname': self.ws.name}])
        self.assertEqual(backup.points(self.ws, session), [
            {'id': 'aaaa', 'time': '2026-12-01T01:00:00Z', 'tags': [], 'complete': False},
            {'id': 'bbbb', 'time': '2026-12-02T01:00:00Z', 'tags': ['tested'], 'complete': False}])

    def test_a_repository_that_was_not_created_says_how(self):
        with self.assertRaisesRegex(backup.BackupError, '--create-repository'):
            backup.points(self.ws, FakeSession())

    def test_a_message_of_restic_is_shown_as_text(self):
        session = mock.Mock()
        session.restic.return_value = {'code': 1, 'stdout': '',
                                       'stderr': '{"message_type":"exit_error","code":1,"message":"Fatal: no route"}\n'}
        with self.assertRaisesRegex(backup.BackupError, r'exit 1\): Fatal: no route$'):
            backup.points(self.ws, session)

    def test_errors_of_restic_do_not_repeat_the_password(self):
        session = mock.Mock()
        session.restic.return_value = {'code': 1, 'stdout': '', 'stderr': 'bad thing pw'}
        with self.assertRaises(backup.BackupError) as caught:
            backup.points(self.ws, session)
        self.assertNotIn('pw', str(caught.exception).replace('bad thing', ''))


class CliTest(unittest.TestCase):
    def run_cli(self, *argv, data=None, pve=None, guest=None):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump(data or config(repo()), f)
            f.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch('workstation.backup.open_sessions') as sessions:
                sessions.return_value = contextlib.nullcontext(FakeSession('pw', []))
                code = cli.main([argv[0], '--config', f.name, '--format', 'json', *argv[1:]],
                                factories=lambda cfg: (pve, mock.Mock(), lambda ws: guest))
        return code, json.loads(out.getvalue())

    def setUp(self):
        os.environ['WS_REPO_PW'] = 'pw'
        self.addCleanup(os.environ.pop, 'WS_REPO_PW')

    def test_points(self):
        code, out = self.run_cli('points')
        self.assertEqual((code, out['result'], list(out['workstations'].values())), (0, 'listed', [{'points': []}]))

    def test_create_repository(self):
        code, out = self.run_cli('backup', '--create-repository')
        self.assertEqual((code, out['result']), (0, 'applied'))
        self.assertEqual(list(out['workstations'].values())[0]['repository'], 'exists already')

    def test_backup_runs_for_every_workstation_with_a_repository_and_says_when_one_is_not_complete(self):
        for result, code, word in (('complete', 0, 'applied'), ('incomplete', 1, 'failed')):
            with mock.patch.object(backup, 'run', lambda *a, **kw: {'result': result}):
                got, out = self.run_cli('backup')
            self.assertEqual((got, out['result']), (code, word))
            self.assertEqual(list(out['workstations'].values()), [{'result': result}])

    def planned(self, **plan):
        data = config(repo())
        data.pop('host_display', None)
        data['workstations'][0]['backup']['schedule'] = plan
        return data

    def test_due_makes_a_scheduled_point_and_says_how_it_went(self):
        import tempfile
        made = []

        def run(*a, **kw):
            made.append(kw)
            return {'result': 'complete'}
        pve_vm = mock.Mock(vm=lambda vmid: {'status': 'stopped'})
        with tempfile.TemporaryDirectory() as state, mock.patch.object(cli, 'state_dir', lambda cfg: Path(state)), \
                mock.patch.object(backup, 'run', run):
            code, out = self.run_cli('backup', '--due', data=self.planned(), pve=pve_vm)
        self.assertEqual((code, out['result']), (0, 'applied'), out)
        self.assertEqual(made, [{'tags': ('scheduled',)}])
        self.assertEqual(list(out['workstations'].values())[0]['backup'], 'complete')

    def test_due_asks_the_running_guest_whether_someone_streams(self):
        import tempfile
        asked = []
        guest = mock.Mock(busy=lambda: asked.append(1) or {'moonlight': False, 'browser': ['anna']})
        pve_vm = mock.Mock(vm=lambda vmid: {'status': 'running'})
        with tempfile.TemporaryDirectory() as state, mock.patch.object(cli, 'state_dir', lambda cfg: Path(state)), \
                mock.patch.object(backup, 'run', lambda *a, **kw: {'result': 'complete'}):
            code, out = self.run_cli('backup', '--due', data=self.planned(), pve=pve_vm, guest=guest)
        self.assertEqual((code, len(asked)), (0, 1), out)
        self.assertTrue(list(out['workstations'].values())[0]['while_in_use'])  # never backed up: made anyway

    def test_the_desktop_the_hosts_kiosk_shows_is_no_person(self):
        import tempfile
        data = self.planned()
        data['host_display'] = {'workstation': data['workstations'][0]['name'], 'connectors': ['HDMI-A-1']}
        guest = mock.Mock(busy=lambda: {'moonlight': False, 'browser': ['anna']})
        pve_vm = mock.Mock(vm=lambda vmid: {'status': 'running'})
        with tempfile.TemporaryDirectory() as state, mock.patch.object(cli, 'state_dir', lambda cfg: Path(state)), \
                mock.patch.object(backup, 'run', lambda *a, **kw: {'result': 'complete'}):
            code, out = self.run_cli('backup', '--due', data=data, pve=pve_vm, guest=guest)
        self.assertEqual(code, 0, out)
        self.assertNotIn('while_in_use', list(out['workstations'].values())[0])

    def test_a_restore_test_by_hand(self):
        from workstation import verify
        with mock.patch.object(verify, 'run', lambda *a, **kw: {'result': 'ok', 'spec': kw['spec']}):
            code, out = self.run_cli('check', '--restore-test', '--point', 'abcd1234', pve=mock.Mock())
        self.assertEqual((code, out['result']), (0, 'applied'), out)
        self.assertEqual(list(out['workstations'].values()), [{'result': 'ok', 'spec': 'abcd1234'}])
        code, out = self.run_cli('points', '--restore-test')
        self.assertEqual(code, 2)

    def test_due_without_a_schedule(self):
        code, out = self.run_cli('backup', '--due')
        self.assertEqual((code, out['result']), (2, 'invalid_config'))
        self.assertIn('backup.schedule', out['error'])

    def test_due_goes_with_nothing_else(self):
        code, out = self.run_cli('backup', '--due', '--dry-run', data=self.planned())
        self.assertEqual((code, out['result']), (2, 'invalid_config'))

    def test_without_a_repository(self):
        data = config(None)
        code, out = self.run_cli('points', data=data)
        self.assertEqual((code, out['result']), (2, 'invalid_config'))


if __name__ == '__main__':
    unittest.main()

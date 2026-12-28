"""A restore from the caller's side: which point, which paths, the order of steps, and the transfer disk."""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_backup_repo import config, repo  # noqa: E402
from workstation import reader, restore  # noqa: E402
from workstation.config import parse_config  # noqa: E402
from workstation.ssh import RemoteError  # noqa: E402


def point(short, time, *tags):
    return {'id': short, 'time': time, 'tags': list(tags), 'complete': 'complete' in tags}


POINTS = [point('aaaa1111', '2026-12-20T02:00:00Z', 'complete'), point('bbbb2222', '2026-12-22T02:00:00Z', 'complete'),
          point('cccc3333', '2026-12-22T09:00:00Z', 'complete', 'before-restore'),
          point('dddd4444', '2026-12-23T02:00:00Z', 'incomplete')]

TREE = {'/home': ['anna', 'ben', 'wsadmin', 'anna.before-restore-20261201-000000', 'lost+found', '.workstation-volume'],
        '/workspace': ['website', 'notes.txt'], '/library': ['anna', 'shared'], '/home/anna': ['docs'],
        '/home/anna/docs': ['a', 'two\nlines']}


class ChooseTest(unittest.TestCase):
    def test_latest_is_the_newest_complete_point_that_is_no_safety_point(self):
        self.assertEqual(restore.choose(POINTS, 'latest')['id'], 'bbbb2222')

    def test_a_day_an_id_and_nothing(self):
        self.assertEqual(restore.choose(POINTS, '2026-12-20')['id'], 'aaaa1111')
        self.assertEqual(restore.choose(POINTS, 'dddd')['id'], 'dddd4444')  # asked for by name: allowed
        self.assertEqual(restore.choose(POINTS, 'cccc3333')['id'], 'cccc3333')
        for spec in ('2026-12-21', 'eeee', '2026-12-23'):
            with self.subTest(spec), self.assertRaises(restore.RestoreError):
                restore.choose(POINTS, spec)


class ItemsTest(unittest.TestCase):
    def items(self, what):
        return restore.items_for(what, lambda folder: TREE.get(folder, []))

    def test_all_is_every_entry_of_the_disks_but_the_services_own_and_old_restores(self):
        self.assertEqual(self.items('all'), ['/home/anna', '/home/ben', '/workspace/website', '/workspace/notes.txt',
                                             '/library/anna', '/library/shared'])

    def test_a_person_a_project_and_a_path(self):
        self.assertEqual(self.items('user:anna'), ['/home/anna', '/library/anna'])
        self.assertEqual(self.items('project:website'), ['/workspace/website'])
        self.assertEqual(self.items('path:/home/anna/docs/a'), ['/home/anna/docs/a'])

    def test_what_is_not_in_the_point_or_not_allowed(self):
        for what in ('user:carla', 'user:wsadmin', 'project:nothing', 'path:/home/anna/nothing', 'path:/etc/passwd',
                     'path:/home', 'path:/home/anna/docs/two\nlines', 'disk:home', 'user:', 'path:/home/anna/../ben'):
            with self.subTest(what), self.assertRaises(restore.RestoreError):
                self.items(what)


class Pve:
    def __init__(self, log):
        self.log, self.n = log, 0
        self.confs = {9700: {'tags': 'ws-reader'}, 9480: {'tags': 'workstation;mine', 'scsi1': 'x:vm-disk-1,serial=ws-home'}}
        self.status = {9700: 'running', 9480: 'running'}

    def vm(self, vmid):
        return {'status': self.status[vmid]}

    def storages(self):
        return [{'storage': 'local-lvm', 'type': 'lvmthin', 'vgname': 'pve', 'thinpool': 'data'}]

    def thin_pools(self):
        return [{'vg': 'pve', 'lv': 'data', 'used': 10 * 1024 ** 3, 'lv_size': 100 * 1024 ** 3, 'metadata_used': 1,
                 'metadata_size': 100}]

    def vm_config(self, vmid):
        return dict(self.confs[vmid])

    def set_config(self, vmid, **options):
        conf = self.confs[vmid]
        for key in options.pop('delete', '').split(','):
            if key.startswith('scsi') and key in conf:
                conf['unused0'] = conf.pop(key).split(',')[0]
                self.log.append(f'unplug {vmid}')
            elif key:
                conf.pop(key, None)
                self.log.append(f'delete disk {vmid}')
        for key, value in options.items():
            if key == 'tags':
                self.log.append(f'tags {value}')
            if key == 'scsi5':
                self.log.append(f'new disk {vmid} {value}')
                value = 'x:vm-9700-disk-5,serial=ws-restore'
            conf[key] = value

    def shutdown(self, vmid, timeout=0):
        self.log.append(f'off {vmid}')
        self.status[vmid] = 'stopped'

    def move_disk(self, vmid, slot, target, target_slot):
        assert self.status[vmid] == 'stopped'
        self.log.append(f'move {vmid}->{target}')
        self.confs[target][target_slot] = self.confs[vmid].pop(slot)


class Session:
    def __init__(self, log, restic_code=0):
        self.log, self.code, self.included, self.more = log, restic_code, None, []
        self.programs, self.images = [], []

    def restic(self, args, password, timeout=0, **kw):
        if args[0] == 'snapshots':
            return {'code': 0, 'stderr': '', 'stdout': json.dumps(
                [{'short_id': p['id'], 'time': p['time'], 'tags': p['tags'], 'hostname': 'ws-games'} for p in POINTS])}
        if args[0] == 'ls' and kw.get('sum'):
            return {'code': 0, 'stderr': '', 'stdout': '', 'files': 3, 'bytes': 3 * 1024 ** 3}
        if args[0] == 'ls':
            nodes = [{'struct_type': 'node', 'path': folder, 'type': 'dir'} for folder in args[3:]]
            nodes += [{'struct_type': 'node', 'path': f'{folder}/{n}', 'type': 'dir'} for folder in args[3:]
                      for n in TREE.get(folder.removeprefix('/ws'), [])]
            return {'code': 0, 'stderr': '', 'stdout': '\n'.join(map(json.dumps, nodes))}
        if args[0] == 'dump':
            if args[-1].endswith('left-out.json'):
                out = [['/home/anna/models/big', 7, 'loadable'], ['/home/ben/c', 1, 'cache'], *self.more]
            else:
                out = {'owners': {'home/anna': [1001, 1001]},
                       'stocktake': {'people': {'anna': {'programs': self.programs, 'images': self.images, 'listed': [
                           {'kind': 'steam', 'name': 'Portal', 'bytes': 1, 'files': 1},
                           *([{'kind': 'image', 'name': 'docker.io/library/alpine:3', 'bytes': 1, 'files': 1}]
                             if self.images else []),
                           *([{'kind': 'flatpak', 'name': 'programs installed for one person', 'bytes': 1, 'files': 1}]
                             if self.programs else []),
                           {'kind': 'huggingface', 'name': 'org/net', 'bytes': 7, 'files': 1}]},
                           'ben': {'listed': [{'kind': 'steam', 'name': 'Other', 'bytes': 1, 'files': 1}]}},
                           'accounts': {'users': {'anna': 1001}, 'groups': {'projects': 2000}}}}
            return {'code': 0, 'stderr': '', 'stdout': json.dumps(out)}
        self.log.append(f'restic {args[0]}')
        return {'code': self.code, 'stderr': 'broken', 'stdout': ''}

    def transfer(self, includes):
        self.included = includes
        self.log.append('mount transfer')

    def unmount(self):
        self.log.append('unmount')


class Guest:
    def __init__(self, log, fail=False, mounted=False):
        self.log, self.fail, self.mounted, self.requests = log, fail, mounted, []
        self.fail_reload = False

    def restore(self, action, request):
        self.requests.append((action, request))
        self.log.append(f'guest {action}')
        if self.fail:
            raise RemoteError('copy failed')
        return {'restored': request.get('items', []), 'beside': [], 'replaced': ['/old']}

    def transfer_mounted(self):
        return self.mounted

    def reload(self, request):
        self.requests.append(('reload', request))
        self.log.append('guest reload')
        if self.fail_reload:
            raise RemoteError('ssh broke')
        return {**({'programs': {'installed': []}} if request.get('programs') else {}),
                'loaded': len(request['files']), 'bytes': 9, 'already_there': 0, 'failed': {'count': 0, 'files': []}}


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
        self.assertEqual(self.ws.vmid, 9480)
        self.log = []

    def run_restore(self, what='user:anna', guest=None, safety=None, session=None, pve=None, spec='latest', **kw):
        session = session or Session(self.log)

        @contextlib.contextmanager
        def open_session(cfg, pve, ws, state, leftovers=None):
            self.log.append('reader')
            if leftovers:
                leftovers()
            yield session

        def make_safety():
            self.log.append('safety point')
            if safety:
                raise safety
            return {'point': 'eeee5555'}
        return restore.run(self.cfg, pve or Pve(self.log), self.ws, guest or Guest(self.log), self.state, what=what,
                           spec=spec, safety=make_safety, open_session=open_session, **kw)

    def test_the_order_of_a_restore(self):
        pve, guest, session = Pve(self.log), Guest(self.log), Session(self.log)
        out = self.run_restore(pve=pve, guest=guest, session=session)
        self.assertEqual(self.log, [
            'safety point', 'reader', 'new disk 9700 local-lvm:5,serial=ws-restore', 'mount transfer', 'restic restore',
            'unmount', 'off 9700', 'move 9700->9480', 'tags workstation;mine;ws-restoring', 'guest apply',
            'unplug 9480', 'delete disk 9480', 'tags workstation;mine'])
        self.assertEqual(session.included, ['/ws/home/anna', '/ws/library/anna'])
        request = guest.requests[0][1]
        self.assertEqual(request['items'], ['/home/anna', '/library/anna'])
        self.assertEqual(request['expect'], {'files': 3, 'bytes': 3 * 1024 ** 3})
        self.assertEqual(request['accounts'], {'users': {'anna': 1001}, 'groups': {'anna': 1001, 'projects': 2000}})
        self.assertEqual((out['point'], out['safety_point'], out['replaced']), ('bbbb2222', 'eeee5555', ['/old']))
        self.assertEqual((out['not_in_point']['files'], out['not_in_point']['paths']), (1, ['/home/anna/models/big']))
        self.assertEqual(json.loads((self.state / f'restore-{self.ws.name}.json').read_text())['result'], 'done')

    SOURCE = ['huggingface', 'https://huggingface.co/o/n/resolve/r/f', 'sha256', 'a' * 64]

    def with_sources(self):
        session = Session(self.log)
        session.more = [['/home/anna/hub/m', 7, 'loadable', self.SOURCE], ['/home/ben/hub/m', 7, 'loadable', self.SOURCE]]
        return session

    def reloaded(self, guest):
        return [r for action, r in guest.requests if action == 'reload']

    def test_what_can_be_loaded_again_is_fetched_after_the_swap_and_after_the_reader_is_done(self):
        guest = Guest(self.log)
        out = self.run_restore(guest=guest, session=self.with_sources(), stamp='20261228-100000')
        self.assertEqual(self.log[-1], 'guest reload')
        self.assertLess(self.log.index('unplug 9480'), self.log.index('guest reload'))
        self.assertEqual(self.reloaded(guest), [{'files': [
            ['/home/anna/hub/m', 7, self.SOURCE, '/home/anna.before-restore-20261228-100000/hub/m']]}])
        self.assertEqual(out['loaded']['loaded'], 1)
        self.assertEqual(out['not_in_point']['paths'], ['/home/anna/models/big'])  # no source: only named
        self.assertEqual(out['install_again'], {'steam': ['Portal']})

    def test_beside_fetches_into_the_copy_beside(self):
        guest = Guest(self.log)
        self.run_restore(guest=guest, session=self.with_sources(), beside=True, stamp='20261228-100000')
        self.assertEqual(self.reloaded(guest)[0]['files'], [
            ['/home/anna.restored-20261228-100000/hub/m', 7, self.SOURCE, '/home/anna/hub/m']])

    def test_fetching_that_fails_does_not_fail_the_restore(self):
        guest = Guest(self.log)
        guest.fail_reload = True
        out = self.run_restore(guest=guest, session=self.with_sources())
        self.assertIn('ssh broke', out['loaded']['error'])
        self.assertEqual(json.loads((self.state / f'restore-{self.ws.name}.json').read_text())['result'], 'done')

    def test_reload_only_changes_nothing_and_fetches_what_is_missing(self):
        guest = Guest(self.log)
        out = self.run_restore(guest=guest, session=self.with_sources(), reload_only=True)
        self.assertEqual(self.log, ['reader', 'guest reload'])
        self.assertEqual(self.reloaded(guest)[0]['files'], [['/home/anna/hub/m', 7, self.SOURCE, None]])
        self.assertEqual((out['point'], out['what']), ('bbbb2222', 'user:anna'))

    PROGRAM = {'ref': 'app/org.x.Y/x86_64/stable', 'remote': 'flathub', 'commit': 'a' * 64}

    def with_programs(self):
        session = Session(self.log)
        session.programs = [self.PROGRAM]
        session.more = [['/home/anna/.local/share/flatpak/app/x', 7, 'loadable']]
        return session

    def test_a_persons_own_flatpak_programs_are_installed_again_when_their_home_is_restored(self):
        guest = Guest(self.log)
        out = self.run_restore(guest=guest, session=self.with_programs(), stamp='20261228-100000')
        self.assertEqual(self.reloaded(guest), [{'files': [], 'programs': {
            'anna': [['app/org.x.Y/x86_64/stable', 'flathub', 'a' * 64]]}}])
        self.assertNotIn('flatpak', out.get('install_again', {}))
        self.assertEqual(out['not_in_point']['paths'], ['/home/anna/models/big'])  # the store comes back
        self.assertIn('programs', out['loaded'])

    IMAGE = {'store': '/library/anna/containers/storage', 'name': 'docker.io/library/alpine', 'tag': '3',
             'digest': 'sha256:' + 'e' * 64}

    def with_images(self):
        session = Session(self.log)
        session.images = [self.IMAGE]
        session.more = [['/library/anna/containers/storage/overlay/x', 7, 'loadable']]
        return session

    def test_a_persons_images_are_pulled_again_when_their_library_is_restored(self):
        guest = Guest(self.log)
        out = self.run_restore(what='all', guest=guest, session=self.with_images(), stamp='20261228-100000')
        self.assertEqual(self.reloaded(guest)[0]['images'],
                         {'anna': [['/library/anna/containers/storage', 'docker.io/library/alpine', '3', 'sha256:' + 'e' * 64]]})
        self.assertNotIn('image', out.get('install_again', {}))
        self.assertNotIn('/library/anna/containers/storage/overlay/x', out['not_in_point']['paths'])

    def test_a_name_that_a_pull_does_not_give_back_is_named(self):
        session = self.with_images()
        session.images = [{**self.IMAGE, 'also': ['localhost/mine:latest']}]
        for pulled, named in ((['anna: docker.io/library/alpine:3'], ['anna: localhost/mine:latest']), ([], None)):
            guest = Guest(self.log)
            guest.reload = lambda request, pulled=pulled: {'images': {'pulled': pulled, 'there': 1, 'failed': []}}
            out = self.run_restore(what='all', guest=guest, session=session, stamp='20261228-10000' + str(len(pulled)))
            self.assertEqual(out['loaded']['images'].get('names_not_given_back'), named)

    def test_beside_pulls_nothing_and_names_the_images(self):
        guest = Guest(self.log)
        out = self.run_restore(what='all', guest=guest, session=self.with_images(), beside=True)
        self.assertFalse([r for r in self.reloaded(guest) if 'images' in r])
        self.assertEqual(out['install_again']['image'], ['docker.io/library/alpine:3'])

    def test_a_restore_of_the_home_alone_leaves_the_image_store_alone(self):
        guest = Guest(self.log)
        self.run_restore(what='path:/home/anna', guest=guest, session=self.with_images())
        self.assertFalse([r for r in self.reloaded(guest) if 'images' in r])

    def test_beside_installs_nothing_and_names_the_programs(self):
        guest = Guest(self.log)
        out = self.run_restore(guest=guest, session=self.with_programs(), beside=True)
        self.assertEqual(self.reloaded(guest), [])
        self.assertEqual(out['install_again']['flatpak'], ['anna: app/org.x.Y/x86_64/stable'])

    def test_all_names_the_copies_of_earlier_restores_it_leaves_out(self):
        out = self.run_restore(what='all', beside=True)
        self.assertEqual(out['old_copies_not_restored'], ['/home/anna.before-restore-20261201-000000'])
        self.assertNotIn('old_copies_not_restored', self.run_restore(what='user:anna', beside=True))

    def test_an_incomplete_point_asked_for_by_name_is_said_to_be_one(self):
        (self.state / f'backup-{self.ws.name}.json').write_text(json.dumps(
            {'point': 'dddd4444', 'unreadable': ['/home/anna/locked'], 'unreadable_count': 1}))
        out = self.run_restore(spec='dddd4444', beside=True)
        self.assertEqual(out['incomplete_point']['unreadable'], ['/home/anna/locked'])
        self.assertNotIn('incomplete_point', self.run_restore(beside=True))

    def test_beside_needs_no_safety_point(self):
        self.run_restore(beside=True)
        self.assertNotIn('safety point', self.log)

    def test_without_a_safety_point_nothing_happens_unless_said_so(self):
        with self.assertRaisesRegex(restore.RestoreError, '--without-safety-point'):
            self.run_restore(safety=RemoteError('no room'))
        self.assertEqual(self.log, ['safety point'])
        out = self.run_restore(safety=RemoteError('no room'), without_safety_point=True)
        self.assertIsNone(out['safety_point'])

    def test_a_restore_that_restic_cannot_finish_gives_the_guest_nothing(self):
        with self.assertRaises(restore.RestoreError):
            self.run_restore(session=Session(self.log, restic_code=1))
        self.assertNotIn('guest apply', self.log)
        self.assertNotIn('move 9700->9480', self.log)
        self.assertEqual(json.loads((self.state / f'restore-{self.ws.name}.json').read_text())['result'], 'failed')

    def test_the_disk_and_the_tag_go_also_when_the_guest_fails(self):
        with self.assertRaises(RemoteError):
            self.run_restore(guest=Guest(self.log, fail=True))
        self.assertEqual(self.log[-3:], ['unplug 9480', 'delete disk 9480', 'tags workstation;mine'])

    def test_a_disk_still_mounted_is_not_pulled(self):
        with self.assertRaisesRegex(restore.RestoreError, 'still mounted'):
            self.run_restore(guest=Guest(self.log, mounted=True))
        self.assertNotIn('unplug 9480', self.log)

    def test_what_an_interrupted_restore_left_is_removed_first(self):
        pve = Pve(self.log)
        pve.confs[9480].update(scsi5='x:vm-9480-disk-9,serial=ws-restore', tags='workstation;ws-restoring')
        pve.confs[9700]['scsi5'] = 'x:vm-9700-disk-5,serial=ws-restore'
        self.run_restore(pve=pve, beside=True)
        self.assertEqual(self.log[1:7], ['unplug 9480', 'delete disk 9480', 'tags workstation',
                                         'unplug 9700', 'delete disk 9700', 'new disk 9700 local-lvm:5,serial=ws-restore'])

    def test_a_pool_without_room_for_the_data_twice_refuses(self):
        pve = Pve(self.log)
        pve.thin_pools = lambda: [{'vg': 'pve', 'lv': 'data', 'used': 85, 'lv_size': 100 * 1024 ** 3 / 1024 ** 3,
                                   'metadata_used': 1, 'metadata_size': 100}]
        with self.assertRaisesRegex(restore.RestoreError, 'thin pool'):
            self.run_restore(pve=pve, beside=True)
        self.assertNotIn('move 9700->9480', self.log)

    def test_a_vm_that_is_not_a_workstation_is_never_touched(self):
        pve, guest = Pve(self.log), Guest(self.log)
        pve.confs[9480]['tags'] = 'mine'
        with self.assertRaisesRegex(restore.RestoreError, 'tagged'):
            self.run_restore(pve=pve, guest=guest)
        with self.assertRaisesRegex(restore.RestoreError, 'tagged'):
            restore.undo(pve, self.ws, guest, self.state)
        self.assertEqual((self.log, guest.requests), ([], []))

    def test_undo_settles_the_record_and_waits_its_turn(self):
        record = self.state / f'restore-{self.ws.name}.json'
        record.write_text(json.dumps({'result': 'running', 'time': 't'}))
        guest = Guest(self.log)
        with reader.lock(self.state), self.assertRaisesRegex(restore.RestoreError, 'another run'):
            restore.undo(Pve(self.log), self.ws, guest, self.state)
        self.assertEqual(guest.requests, [])
        restore.undo(Pve(self.log), self.ws, guest, self.state)
        self.assertEqual(json.loads(record.read_text())['result'], 'done')

    def test_a_stopped_vm_cannot_be_restored_into(self):
        pve = Pve(self.log)
        pve.status[9480] = 'stopped'
        with self.assertRaisesRegex(restore.RestoreError, 'running'):
            self.run_restore(pve=pve)
        self.assertEqual(self.log, [])


if __name__ == '__main__':
    unittest.main()

"""The guest's side of a restore: copy beside, check, swap by renaming, never lose what was there."""
import json
import contextlib
import fcntl
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import restore  # noqa: E402

STAMP = '20261228-120000'


class Tree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'guest'
        self.source = Path(tmp.name) / 'transfer'
        self.journal = Path(tmp.name) / 'journal.json'
        (self.base / 'home').mkdir(parents=True)
        (self.base / 'workspace').mkdir()

    def put(self, root, rel, text):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def apply(self, items, **more):
        request = {'items': items, 'stamp': STAMP, **more}
        return restore.apply(request, str(self.source), str(self.journal), base=str(self.base))

    def read(self, rel):
        return (self.base / rel).read_text()


class ApplyTest(Tree):
    def setUp(self):
        super().setUp()
        self.put(self.base, 'home/anna/docs/a', 'today')
        self.put(self.base, 'home/anna/docs/new', 'only today')
        self.put(self.source, 'home/anna/docs/a', 'then')
        os.link(self.source / 'home/anna/docs/a', self.source / 'home/anna/docs/hard')
        (self.source / 'home/anna/docs/soft').symlink_to('a')

    def test_a_folder_is_swapped_and_the_old_one_stays_beside_it(self):
        out = self.apply(['/home/anna/docs'], expect={'files': 2, 'bytes': 8})
        self.assertEqual(self.read('home/anna/docs/a'), 'then')
        self.assertFalse((self.base / 'home/anna/docs/new').exists())
        self.assertEqual(self.read(f'home/anna/docs.before-restore-{STAMP}/new'), 'only today')
        self.assertEqual(os.readlink(self.base / 'home/anna/docs/soft'), 'a')
        self.assertEqual((self.base / 'home/anna/docs/a').stat().st_ino, (self.base / 'home/anna/docs/hard').stat().st_ino)
        self.assertEqual(out['replaced'], [f'/home/anna/docs.before-restore-{STAMP}'])
        self.assertEqual(sorted(os.listdir(self.base / 'home/anna')), ['docs', f'docs.before-restore-{STAMP}'])

    def test_beside_leaves_todays_version_where_it_is(self):
        out = self.apply(['/home/anna/docs'], beside=True)
        self.assertEqual(self.read('home/anna/docs/a'), 'today')
        self.assertEqual(self.read(f'home/anna/docs.restored-{STAMP}/a'), 'then')
        self.assertEqual(out['beside'], [f'/home/anna/docs.restored-{STAMP}'])

    def test_a_single_file_and_a_file_that_is_gone(self):
        self.put(self.source, 'home/anna/gone', 'back')
        self.apply(['/home/anna/docs/a', '/home/anna/gone'])
        self.assertEqual((self.read('home/anna/docs/a'), self.read('home/anna/gone')), ('then', 'back'))
        self.assertEqual(self.read(f'home/anna/docs/a.before-restore-{STAMP}'), 'today')
        self.assertEqual(self.read('home/anna/docs/new'), 'only today')

    def test_fewer_files_than_the_point_holds_changes_nothing(self):
        with self.assertRaisesRegex(restore.RestoreError, 'point holds'):
            self.apply(['/home/anna/docs'], expect={'files': 3, 'bytes': 8})
        self.assertEqual(self.read('home/anna/docs/a'), 'today')
        self.assertEqual(os.listdir(self.base / 'home/anna'), ['docs'])

    def test_an_item_that_is_not_on_the_transfer_disk_changes_nothing(self):
        with self.assertRaises(restore.RestoreError):
            self.apply(['/home/anna/docs', '/home/anna/never'])
        self.assertEqual(self.read('home/anna/docs/a'), 'today')

    def test_no_room_changes_nothing(self):
        with self.assertRaisesRegex(restore.RestoreError, 'room'):
            restore.apply({'items': ['/home/anna/docs'], 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), free=lambda path: 3)
        self.assertEqual(os.listdir(self.base / 'home/anna'), ['docs'])

    def test_only_paths_below_the_data_disks_and_never_the_services_account(self):
        for item in ('/etc/passwd', '/home', '/home/../etc', '/home/wsadmin', '/home/wsadmin/.ssh', 'home/anna',
                     '/workspace', '/home/anna/'):
            with self.subTest(item), self.assertRaises(restore.RestoreError):
                self.apply([item])

    def test_a_link_on_the_way_is_not_followed(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (self.base / 'home/anna/link').symlink_to(outside)
        self.put(self.source, 'home/anna/link/x', 'x')
        with self.assertRaises(restore.RestoreError):
            self.apply(['/home/anna/link/x'])
        self.assertEqual(os.listdir(outside), [])


class SwapTest(Tree):
    def setUp(self):
        super().setUp()
        for name in ('a', 'b'):
            self.put(self.base, f'workspace/{name}/f', 'today')
            self.put(self.source, f'workspace/{name}/f', 'then')
        self.items = ['/workspace/a', '/workspace/b']

    def test_an_interrupted_swap_is_finished_by_the_next_call(self):
        calls = []

        def rename(a, b):
            calls.append(1)
            if len(calls) == 3:
                raise KeyboardInterrupt
            os.rename(a, b)
        with self.assertRaises(KeyboardInterrupt):
            restore.apply({'items': self.items, 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), rename=rename)
        self.assertEqual(restore.finish(str(self.journal)), True)
        self.assertEqual((self.read('workspace/a/f'), self.read('workspace/b/f')), ('then', 'then'))
        self.assertEqual(self.read(f'workspace/b.before-restore-{STAMP}/f'), 'today')
        self.assertEqual(restore.finish(str(self.journal)), False)

    def test_undo_swaps_back_and_can_itself_be_undone(self):
        self.apply(self.items)
        self.put(self.base, 'workspace/a/f', 'worked on since')
        restore.undo(str(self.journal))
        self.assertEqual(self.read('workspace/a/f'), 'today')
        self.assertEqual(self.read(f'workspace/a.before-restore-{STAMP}/f'), 'worked on since')
        restore.undo(str(self.journal))
        self.assertEqual(self.read('workspace/a/f'), 'worked on since')

    def test_undo_of_something_that_was_not_there_before_keeps_it_aside(self):
        self.put(self.source, 'workspace/c', 'back')
        self.apply(['/workspace/c'])
        restore.undo(str(self.journal))
        self.assertFalse((self.base / 'workspace/c').exists())
        self.assertEqual(self.read(f'workspace/c.before-restore-{STAMP}'), 'back')

    def test_undo_signs_out_whose_home_is_swapped_before_anything_moves(self):
        self.apply(self.items)
        seen = []
        restore.undo(str(self.journal), sign_out=lambda paths: seen.append((paths, self.read('workspace/a/f'))))
        self.assertEqual(seen, [([f'{self.base}{i}' for i in self.items], 'then')])

    def test_undo_without_a_restore_says_so(self):
        with self.assertRaises(restore.RestoreError):
            restore.undo(str(self.journal))


class HardLinkOwnerTest(Tree):
    def test_a_file_with_two_names_is_given_to_its_owner_once(self):
        # two accounts that swapped their numbers: mapping the same file twice would give it back to the wrong one
        self.put(self.source, 'workspace/p/a', 'x')
        os.link(self.source / 'workspace/p/a', self.source / 'workspace/p/b')
        me = os.getuid()
        calls = []
        with mock.patch.object(restore.os, 'lchown', lambda path, uid, gid: calls.append(os.lstat(path).st_ino)), \
                mock.patch.object(restore.os, 'chmod', lambda *a: None):
            restore._own(str(self.source / 'workspace/p'), {me: me + 1, me + 1: me}, {})
        self.assertEqual(len(calls), len(set(calls)))


class HostileTreeTest(Tree):
    """The folders belong to people of the workstation, who may change them while root works there."""

    def setUp(self):
        super().setUp()
        self.outside = self.base / 'outside'
        self.put(self.outside, 'shadow', 'secret')
        self.put(self.base, 'home/anna/docs/shadow', 'today')
        self.put(self.source, 'home/anna/docs/shadow', 'then')

    def untouched(self):
        self.assertEqual({p.name: p.read_text() for p in self.outside.iterdir()}, {'shadow': 'secret'})

    def test_a_folder_swapped_for_a_link_while_the_copy_runs_leads_nowhere(self):
        docs = self.base / 'home/anna/docs'

        def copy(source, target):
            os.rename(docs, self.base / 'home/anna/moved')
            docs.symlink_to(self.outside)
            restore._copy(source, target)
        restore.apply({'items': ['/home/anna/docs/shadow'], 'stamp': STAMP}, str(self.source), str(self.journal),
                      base=str(self.base), copy=copy)
        self.untouched()
        self.assertEqual(self.read('home/anna/moved/shadow'), 'then')  # in the folder that was checked
        self.assertEqual(self.read(f'home/anna/moved/shadow.before-restore-{STAMP}'), 'today')

    def test_a_link_waiting_where_the_copy_goes_is_refused(self):
        (self.base / f'home/anna/docs/.ws-restore-{STAMP}-0').symlink_to(self.outside)
        with self.assertRaises(restore.RestoreError):
            self.apply(['/home/anna/docs/shadow'])
        self.untouched()

    def test_nobody_but_root_can_reach_the_copy_while_it_is_made(self):
        seen = []

        def copy(source, target):
            seen.append(os.stat(os.path.dirname(target)).st_mode & 0o777)
            restore._copy(source, target)
        restore.apply({'items': ['/home/anna/docs/shadow'], 'stamp': STAMP}, str(self.source), str(self.journal),
                      base=str(self.base), copy=copy)
        self.assertEqual(seen, [0o700])
        self.assertEqual(sorted(os.listdir(self.base / 'home/anna/docs')), ['shadow', f'shadow.before-restore-{STAMP}'])

    def test_a_link_put_on_the_way_after_an_interrupted_swap_is_not_followed(self):
        def rename(a, b):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            restore.apply({'items': ['/home/anna/docs/shadow'], 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), rename=rename)
        os.rename(self.base / 'home/anna/docs', self.base / 'home/anna/moved')
        (self.base / 'home/anna/docs').symlink_to(self.outside)
        with self.assertRaises(restore.RestoreError):
            restore.finish(str(self.journal))
        self.untouched()

    def test_what_appears_at_the_place_during_an_interrupted_swap_is_kept_too(self):
        calls = []

        def rename(a, b):
            calls.append(1)
            if len(calls) == 2:
                raise KeyboardInterrupt
            os.rename(a, b)
        with self.assertRaises(KeyboardInterrupt):
            restore.apply({'items': ['/home/anna/docs/shadow'], 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), rename=rename)
        self.put(self.base, 'home/anna/docs/shadow', 'written meanwhile')
        restore.finish(str(self.journal))
        docs = self.base / 'home/anna/docs'
        self.assertEqual(sorted(p.read_text() for p in docs.iterdir()), ['then', 'today', 'written meanwhile'])
        self.assertEqual(self.read('home/anna/docs/shadow'), 'then')


class SignOutAndKeptTest(Tree):
    def setUp(self):
        super().setUp()
        self.put(self.base, 'workspace/a/f', 'today')
        self.put(self.source, 'workspace/a/f', 'then')

    def test_signed_out_only_when_the_copy_is_there_and_right_before_the_swap(self):
        seen = []

        def sign_out(paths):
            box = next((self.base / 'workspace').glob('.ws-restore-*'))
            seen.append((paths, self.read('workspace/a/f'), (box / '0/f').read_text()))
        restore.apply({'items': ['/workspace/a'], 'stamp': STAMP}, str(self.source), str(self.journal),
                      base=str(self.base), sign_out=sign_out)
        self.assertEqual(seen, [([f'{self.base}/workspace/a'], 'today', 'then')])

    def test_nobody_is_signed_out_when_nothing_is_replaced_or_the_copy_fails(self):
        seen = []

        def fail(source, target):
            raise OSError('no')
        with self.assertRaises(OSError):
            restore.apply({'items': ['/workspace/a'], 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), copy=fail, sign_out=seen.append)
        restore.apply({'items': ['/workspace/a'], 'stamp': STAMP, 'beside': True}, str(self.source), str(self.journal),
                      base=str(self.base), sign_out=seen.append)
        self.assertEqual(seen, [])

    def test_what_is_kept_beside_is_noted_with_its_size_and_follows_an_undo(self):
        self.put(self.base, 'workspace/a/big', 'x' * 100_000)
        self.apply(['/workspace/a'])
        aside = f'{self.base}/workspace/a.before-restore-{STAMP}'
        first = restore.kept(str(self.journal))
        self.assertEqual([e['path'] for e in first], [aside])
        self.assertGreater(first[0]['bytes'], 100_000)
        restore.undo(str(self.journal), sign_out=lambda paths: None)
        self.assertLess(restore.kept(str(self.journal))[0]['bytes'], 100_000)
        shutil.rmtree(aside)
        self.assertEqual(restore.kept(str(self.journal)), [])


class BackgroundProgramsTest(Tree):
    """A browser session is a system service that runs as the person: signing out does not end it."""

    def test_their_services_start_again_after_the_swap(self):
        self.put(self.base, 'workspace/a/f', 'today')
        self.put(self.source, 'workspace/a/f', 'then')
        seen = []
        with mock.patch.object(restore, '_start', lambda units: seen.append((units, self.read('workspace/a/f')))):
            restore.apply({'items': ['/workspace/a'], 'stamp': STAMP}, str(self.source), str(self.journal),
                          base=str(self.base), sign_out=lambda paths: ['x@anna.service'])
        self.assertEqual(seen, [(['x@anna.service'], 'then')])

    def test_signing_out_stops_their_services_first_and_ends_what_is_left(self):
        done = []

        def run(argv, **kw):
            done.append(' '.join(argv))
            out = 'anna\n' if argv[1:3] == ['show', '-p'] and argv[-1] == 'kasm@anna.service' else 'root\n'
            code = 0 if argv[0] == 'pgrep' else 0
            return subprocess.CompletedProcess(argv, code, out, '')
        with mock.patch.object(restore.subprocess, 'run', run), mock.patch.object(restore.time, 'sleep', lambda s: None), \
                mock.patch.object(restore, '_services', lambda name: ['kasm@anna.service', 'lightdm.service']):
            units = restore._sign_out(['/home/anna', '/workspace/a', '/home/anna/docs'])
        self.assertEqual(units, ['kasm@anna.service'])
        self.assertEqual([d for d in done if not d.startswith(('systemctl show', 'pgrep'))],
                         ['systemctl stop kasm@anna.service', 'loginctl terminate-user anna', 'pkill -KILL -u anna'])

    def test_which_services_run_as_a_person(self):
        groups = {'10': '0::/system.slice/system-workstation\\x2dkasm.slice/workstation-kasm@anna.service',
                  '11': '0::/user.slice/user-1001.slice/session-3.scope', '12': '0::/system.slice/lightdm.service',
                  '13': '0::/system.slice/other.service'}
        with tempfile.TemporaryDirectory() as proc:
            for pid, group in groups.items():
                Path(proc, pid).mkdir()
                Path(proc, pid, 'cgroup').write_text(group + '\n')
            owner = os.getuid()
            with mock.patch.object(restore.pwd, 'getpwnam', lambda n: mock.Mock(pw_uid=owner)):
                self.assertEqual(restore._services('anna', proc),
                                 ['lightdm.service', 'other.service', 'workstation-kasm@anna.service'])
            with mock.patch.object(restore.pwd, 'getpwnam', lambda n: mock.Mock(pw_uid=owner + 1)):
                self.assertEqual(restore._services('anna', proc), [])


class OneAtATimeTest(unittest.TestCase):
    def test_a_second_call_in_the_workstation_is_refused_while_one_runs(self):
        with tempfile.TemporaryDirectory() as tmp, open(f'{tmp}/lock', 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            out = io.StringIO()
            with mock.patch.object(restore, 'LOCK', f'{tmp}/lock'), mock.patch.object(restore.sys, 'stdin', io.StringIO('{}')), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(restore.main(['undo']), 1)
            self.assertIn('still running', json.loads(out.getvalue())['error'])


class OwnerTest(unittest.TestCase):
    def test_owners_follow_the_name_on_a_new_machine(self):
        then = {'users': {'anna': 1001, 'ben': 1002}, 'groups': {'anna': 1001, 'projects': 2000}}
        now = {'users': {'anna': 1002, 'ben': 1001}, 'groups': {'anna': 1002, 'projects': 2005}}
        users, groups = restore.id_maps(then, now)
        self.assertEqual(users, {1001: 1002, 1002: 1001})
        self.assertEqual(groups, {1001: 1002, 2000: 2005})

    def test_ids_inside_access_lists_follow_too(self):
        def acl(*entries):
            return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *e) for e in entries)
        undefined = 0xffffffff
        before = acl((1, 6, undefined), (2, 4, 1001), (4, 4, undefined), (8, 6, 2000), (16, 6, undefined), (32, 0, undefined))
        after = acl((1, 6, undefined), (2, 4, 1002), (4, 4, undefined), (8, 6, 2005), (16, 6, undefined), (32, 0, undefined))
        self.assertEqual(restore.map_acl(before, {1001: 1002}, {2000: 2005}), after)


if __name__ == '__main__':
    unittest.main()

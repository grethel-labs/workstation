"""Taking, reading and clearing a backup snapshot; the guest is quieted around it; recovery outlives the run."""
import contextlib
import io
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'guest'))

import quiesce  # noqa: E402
from listening import listen_for_stop  # noqa: E402
from test_backup_repo import config, repo  # noqa: E402
from workstation import apply as ops, reader, snapshot, watch  # noqa: E402
from workstation.config import parse_config  # noqa: E402
from workstation.proxmox import PveError  # noqa: E402
from workstation.ssh import RemoteError  # noqa: E402

NAME = 'ws-backup-0123456789abcdef'


class Log:
    def __init__(self):
        self.done = []


class Pve:
    def __init__(self, log, status='running', fail=None, task_log='TASK OK', running_after_failure=False):
        self.log, self.status, self.fail, self.text, self.still = log.done, status, fail, task_log, running_after_failure
        self.lock, self.names, self.status_of = None, [], {}

    def vm(self, vmid):
        return {'status': self.status_of.get(vmid, 'running' if vmid == 9700 else self.status)}

    def vm_config(self, vmid):
        return {'lock': self.lock} if self.lock else {}

    def snapshots(self, vmid):
        return [{'name': n} for n in [*self.names, 'current']]

    def snapshot(self, vmid, name, description):
        self.log.append(f'snapshot {name}')
        self.names.append(name)
        return 'UPID:x'

    def wait(self, upid, timeout=0):
        if self.fail:
            self.lock = 'snapshot'
            raise PveError(self.fail)

    def task_running(self, upid):
        return self.still

    def task_log(self, upid):
        return self.text

    def shutdown(self, vmid, timeout=0):
        self.log.append('reader off')
        self.status_of[vmid] = 'stopped'

    def delete_snapshot(self, vmid, name):
        self.log.append(f'delete {name}')
        self.names.remove(name)


class Host:
    def __init__(self, log, pve, recovered=True):
        self.log, self.pve, self.recovered = log.done, pve, recovered

    def snap_attach(self, vmid, reader_vmid, name):
        self.log.append(f'attach {name}')
        return {'attached': ['home', 'workspace']}

    def snap_detach(self, reader_vmid):
        self.log.append('detach')
        return {'detached': []}

    def snap_recover(self, vmid):
        self.log.append('recover')
        if self.recovered:
            self.pve.lock = None
            self.pve.names.clear()
            return {'recovered': True}
        return {'recovered': False, 'reason': 'a task is still running'}


class Guest:
    def __init__(self, log):
        self.log = log.done

    def quiesce(self, action):
        self.log.append(f'quiesce {action}')


class Session:
    snapshot_name, state = NAME, None

    def __init__(self, log):
        self.log = log.done

    def mount_snapshots(self, names):
        self.log.append('mount ' + ','.join(names))
        return names

    def unmount(self):
        self.log.append('unmount')


class Watcher:
    def __init__(self, log):
        self.log = log.done

    def done(self):
        self.log.append('watch done')


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.cfg = parse_config(config(repo()))
        self.ws = self.cfg.workstations[0]
        self.log = Log()

    def disks(self, pve, host=None):
        def watcher(cfg, ws, name, state):
            self.log.done.append('watch')
            return Watcher(self.log)
        return snapshot.disks(self.cfg, pve, host or Host(self.log, pve), self.ws, Session(self.log), Guest(self.log),
                              watcher=watcher)

    def test_order_of_a_run(self):
        with self.disks(Pve(self.log)) as info:
            self.log.done.append('read')
        self.assertEqual(info, {'snapshot': NAME, 'frozen': True, 'disks': ['home', 'workspace']})
        self.assertEqual(self.log.done, [
            'watch', 'quiesce prepare', f'snapshot {NAME}', 'quiesce restore', f'attach {NAME}', 'mount home,workspace',
            'read', 'unmount', 'reader off', 'detach', f'delete {NAME}', 'watch done'])

    def test_sigterm_during_the_cleanup_does_not_break_it_off(self):
        pve = Pve(self.log)
        real = pve.shutdown

        def shutdown(vmid, timeout=0):
            os.kill(os.getpid(), signal.SIGTERM)
            real(vmid)
        pve.shutdown = shutdown
        listen_for_stop(self)
        with self.assertRaises(SystemExit) as stopped:
            with self.disks(pve):
                pass
        self.assertEqual(stopped.exception.code, 143)
        self.assertEqual(self.log.done[-5:], ['unmount', 'reader off', 'detach', f'delete {NAME}', 'watch done'])

    def test_everything_is_given_back_when_reading_fails(self):
        with self.assertRaises(RuntimeError):
            with self.disks(Pve(self.log)):
                raise RuntimeError('boom')
        self.assertEqual(self.log.done[-5:], ['unmount', 'reader off', 'detach', f'delete {NAME}', 'watch done'])

    def test_a_disk_that_cannot_be_unmounted_is_released_by_stopping_the_reader(self):
        session = Session(self.log)

        def stuck():
            raise RemoteError('target is busy')
        session.unmount = stuck
        pve = Pve(self.log)
        with snapshot.disks(self.cfg, pve, Host(self.log, pve), self.ws, session, Guest(self.log),
                            watcher=lambda *a: Watcher(self.log)):
            pass
        self.assertEqual(self.log.done[-4:], ['reader off', 'detach', f'delete {NAME}', 'watch done'])

    def test_a_stopped_vm_is_not_quieted(self):
        with self.disks(Pve(self.log, status='stopped')) as info:
            pass
        self.assertFalse([x for x in self.log.done if x.startswith('quiesce')])
        self.assertTrue(info['frozen'])

    def test_a_snapshot_without_freeze_says_so(self):
        text = "VM 9490 qga command 'guest-fsfreeze-freeze' failed - got timeout\nTASK OK"
        with self.disks(Pve(self.log, task_log=text)) as info:
            pass
        self.assertFalse(info['frozen'])

    def test_a_task_that_died_is_recovered_at_once(self):
        with self.assertRaises(snapshot.SnapshotError):
            with self.disks(Pve(self.log, fail='unexpected status')):
                self.fail('nothing to read')
        self.assertEqual(self.log.done[-3:], ['recover', 'quiesce restore', 'watch done'])
        self.assertNotIn(f'attach {NAME}', self.log.done)

    def test_a_task_that_still_runs_is_left_to_the_watcher(self):
        with self.assertRaises(snapshot.SnapshotError):
            with self.disks(Pve(self.log, fail='did not finish', running_after_failure=True)):
                pass
        self.assertNotIn('recover', self.log.done)
        self.assertNotIn('watch done', self.log.done)

    def test_the_first_snapshot_after_a_killed_one_is_tried_again_once(self):
        stale = "task x failed: VM 9428 qmp command 'savevm-start' failed - VM snapshot already started"
        for failures, works in ((1, True), (2, False)):
            self.log.done.clear()
            pve = Pve(self.log)
            left = [failures]

            def wait(upid, timeout=0):
                if left[0]:
                    left[0] -= 1
                    pve.names.clear()  # the failed task cleans up after itself
                    raise PveError(stale)
            pve.wait = wait
            with self.subTest(failures=failures):
                if works:
                    with self.disks(pve):
                        pass
                else:
                    with self.assertRaises(snapshot.SnapshotError):
                        with self.disks(pve):
                            pass
                self.assertEqual(self.log.done.count(f'snapshot {NAME}'), 2)

    def test_clearing_first_releases_then_detaches_then_deletes(self):
        pve = Pve(self.log)
        pve.names = [NAME, 'before-upgrade', 'ws-backup-vor-update']
        snapshot.clear(self.cfg, pve, Host(self.log, pve), self.ws)
        self.assertEqual(self.log.done, ['detach', f'delete {NAME}'])
        self.assertEqual(pve.names, ['before-upgrade', 'ws-backup-vor-update'])
        self.log.done.clear()
        pve.lock, pve.names = 'snapshot', [NAME]
        snapshot.clear(self.cfg, pve, Host(self.log, pve), self.ws)
        self.assertEqual(self.log.done, ['recover', 'detach'])

    def test_only_our_own_form_of_name_and_description_is_ours(self):
        ours, listed = NAME, [
            {'name': NAME, 'description': snapshot.DESCRIPTION + '\n'},
            {'name': 'ws-backup-' + 'c' * 16},  # no description in the answer
            {'name': 'ws-backup-vor-update'}, {'name': 'ws-backup-' + 'a' * 15}, {'name': 'ws-backup-' + 'a' * 17},
            {'name': 'ws-backup-' + 'A' * 16}, {'name': NAME[:-1] + 'e', 'description': 'keep me\n'},
            {'name': 'current', 'description': 'You are here!'}]
        pve = Pve(self.log)
        pve.snapshots = lambda vmid: listed
        self.assertEqual(snapshot.names(pve, 9490), [ours, 'ws-backup-' + 'c' * 16])

    def test_health_does_not_claim_a_hand_made_snapshot(self):
        pve = Pve(self.log)
        pve.vm = lambda vmid: {'status': 'stopped', 'lock': 'snapshot'}
        pve.snapshots = lambda vmid: [{'name': 'ws-backup-vor-update'}]
        cfg, _ = ops.scoped(self.cfg, 'ws-games')
        entry = ops.status(cfg, pve, None, None, False)['workstations']['ws-games']
        self.assertNotIn('backup_snapshot', entry)
        pve.snapshots = lambda vmid: [{'name': NAME, 'description': snapshot.DESCRIPTION}]
        entry = ops.status(cfg, pve, None, None, False)['workstations']['ws-games']
        self.assertEqual(entry['backup_snapshot'], {'lock': 'snapshot', 'left': [NAME]})

    def test_volumes_left_behind_are_reported(self):
        pve = Pve(self.log)
        pve.lock = 'snapshot'
        host = Host(self.log, pve)
        host.snap_recover = lambda vmid: {'recovered': True, 'left_volumes': ['pve/snap_x']}
        warnings = []
        snapshot.clear(self.cfg, pve, host, self.ws, warn=warnings.append)
        self.assertIn('pve/snap_x', warnings[0])

    def test_clearing_waits_for_no_running_task(self):
        pve = Pve(self.log)
        pve.lock = 'snapshot'
        with self.assertRaises(snapshot.SnapshotError):
            snapshot.clear(self.cfg, pve, Host(self.log, pve, recovered=False), self.ws)


class WatchTest(unittest.TestCase):
    def follow(self, line, answers):
        calls, waited = [], []

        def recover():
            calls.append(1)
            answer = answers.pop(0) if answers else {'recovered': False, 'reason': 'not locked by a snapshot'}
            if isinstance(answer, Exception):
                raise answer
            return answer
        watch.follow(io.StringIO(line), recover, lambda: None, contextlib.nullcontext, waited.append)
        return len(calls)

    def test_a_run_that_said_done_leaves_nothing_to_do(self):
        self.assertEqual(self.follow('done\n', []), 0)

    def test_a_run_that_vanished_is_followed_until_the_vm_is_free(self):
        running = {'recovered': False, 'reason': 'a task is still running'}
        self.assertEqual(self.follow('', [running, running, {'recovered': True}]), 3)

    def test_not_locked_is_looked_at_a_few_times_and_errors_are_retried(self):
        self.assertEqual(self.follow('', []), 3)
        self.assertEqual(self.follow('', [RemoteError('no route'), {'recovered': True}]), 2)


class MountTest(unittest.TestCase):
    def test_read_only_and_noload_only_when_the_journal_is_open(self):
        lsblk = json.dumps({'blockdevices': [{'path': '/dev/sdc', 'serial': 'ws-snap-home'}]})
        commands = []

        class Runner:
            def run(self, command, stdin=None, timeout=0):
                commands.append(command)
                if command[0] == 'lsblk':
                    return lsblk
                if 'mount' in command and 'noload' not in command[command.index('-o') + 1]:
                    raise RemoteError('cannot mount read-only')
                return ''
        s = reader.Session(Runner(), None, 'ws-reader-' + '0123456789abcdef' * 2)
        self.assertEqual(s.snapshot_name, NAME)
        self.assertEqual(s.mount_snapshots(['home']), ['home'])
        mounts = [c[c.index('-o') + 1] for c in commands if 'mount' in c]
        self.assertEqual(mounts, ['ro,nosuid,nodev,noexec', 'ro,noload,nosuid,nodev,noexec'])
        s.unmount()
        self.assertEqual(commands[-1], ['sudo', 'umount', '/ws/home'])


class QuiesceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vm = Path(self.tmp.name) / 'vm'
        self.vm.mkdir()
        self.commands = []

    def values(self, **v):
        for key, value in v.items():
            (self.vm / key).write_text(f'{value}\n')

    def read(self):
        return {k: int((self.vm / k).read_text()) for k in ('dirty_bytes', 'dirty_ratio',
                                                            'dirty_background_bytes', 'dirty_background_ratio')}

    def act(self, action):
        quiesce.main(action, vm=self.vm, state=Path(self.tmp.name) / 'state.json', call=self.commands.append)

    def kernel_writes(self):
        pass

    def test_lowered_synced_and_put_back_as_it_was(self):
        self.values(dirty_bytes=0, dirty_ratio=20, dirty_background_bytes=0, dirty_background_ratio=10)
        self.act('prepare')
        self.assertEqual((self.read()['dirty_bytes'], self.read()['dirty_background_bytes']), (64 << 20, 16 << 20))
        timer = next(c for c in self.commands if c[0] == 'systemd-run')
        self.assertIn('--on-active=900', timer)
        self.assertEqual(timer[-1], 'restore')
        self.assertLess(self.commands.index(timer), self.commands.index(['sync']))
        self.values(dirty_ratio=0, dirty_background_ratio=0)  # the kernel clears the ratios
        self.act('prepare')  # a second call keeps the first values
        self.act('restore')
        self.assertEqual((self.read()['dirty_ratio'], self.read()['dirty_background_ratio']), (20, 10))
        self.act('restore')  # nothing left to put back

    def test_bytes_that_were_set_stay_bytes(self):
        self.values(dirty_bytes=1 << 30, dirty_ratio=0, dirty_background_bytes=1 << 20, dirty_background_ratio=0)
        self.act('prepare')
        self.act('restore')
        self.assertEqual((self.read()['dirty_bytes'], self.read()['dirty_background_bytes']), (1 << 30, 1 << 20))


class HealthTest(unittest.TestCase):
    def test_a_halted_vm_and_a_left_snapshot_are_problems(self):
        cfg, _ = ops.scoped(parse_config(config(repo())), 'ws-games')
        name = 'ws-games'
        for entry, word in (({'lock': 'snapshot', 'left': [NAME]}, 'locked by a backup snapshot'),
                            ({'lock': None, 'left': [NAME]}, 'left behind')):
            st = {'workstations': {name: {'vm': 'stopped', 'backup_snapshot': entry}}}
            self.assertTrue([p for p in ops.health_problems(cfg, st) if word in p], entry)


if __name__ == '__main__':
    unittest.main()

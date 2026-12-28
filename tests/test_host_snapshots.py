"""The helper's three snapshot verbs, with a stand-in for qm that keeps the VM configuration files."""
import json
import stat
import sys
import textwrap
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_host_helper import HELPER, HostEnv  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'guest'))

from volumes import VOLUMES as GUEST_VOLUMES  # noqa: E402
from workstation.config import VOLUMES  # noqa: E402

HOME, WORKSPACE = VOLUMES['home'][1], VOLUMES['workspace'][1]  # the serials `apply` gives the data disks

MARK = 'ws-reader-' + '0123456789abcdef' * 2
SNAP = 'ws-backup-0123456789abcdef'

QM = textwrap.dedent('''\
    #!/usr/bin/env python3
    import os, re, sys
    args = sys.argv[1:]
    with open(os.environ['WS_STUB_LOG'], 'a') as log:
        log.write('qm ' + ' '.join(args) + '\\n')
    root = os.environ['WS_HOST_ROOT']
    state = lambda name: os.path.join(root, name)
    verb, vmid = args[0], args[1] if args[0] != 'guest' else args[2]
    path = f'{root}/etc/pve/qemu-server/{vmid}.conf'
    head, sep, rest = open(path).read().partition('\\n[')
    lines = head.splitlines()
    def save(lines, rest=sep + rest):
        open(path, 'w').write('\\n'.join(lines) + '\\n' + rest)
    if verb == 'set' and args[2] == '--delete':
        if not os.path.exists(state('unplug-fails')):
            save([x for x in lines if not x.startswith(args[3] + ':')])
    elif verb == 'set':
        save(lines + [f'{args[2][2:]}: {args[3]}'])
    elif verb == 'unlock':
        save([x for x in lines if not x.startswith('lock:')])
    elif verb == 'status':
        stopped = os.path.exists(state('reader-runs')) is False and vmid == '9700'
        print('status: stopped' if stopped else open(state('status')).read())
    elif verb == 'guest' and args[3] == 'fsfreeze-status':
        print(open(state('freeze')).read())
    elif verb == 'delsnapshot':
        if os.path.exists(state('delete-fails-once')):
            os.unlink(state('delete-fails-once'))
            sys.exit('snapshot already started')
        blocks = [b for b in (sep + rest).split('\\n[') if b and not b.startswith(args[2] + ']')]
        save(lines, ''.join('\\n[' + b for b in blocks))
''')


class Env(HostEnv):
    def __init__(self):
        super().__init__()
        (self.bin / 'qm').write_text(QM)
        for name in ('lvchange',):
            p = self.bin / name
            p.write_text('#!/bin/sh\nprintf \'%s\\n\' "lvchange $*" >> "$WS_STUB_LOG"\n')
            p.chmod(p.stat().st_mode | stat.S_IEXEC)
        lvs = self.bin / 'lvs'
        lvs.write_text('#!/bin/sh\nprintf \'%s\\n\' "lvs $*" >> "$WS_STUB_LOG"\ncat "$WS_HOST_ROOT/volumes" 2>/dev/null || true\n')
        lvs.chmod(lvs.stat().st_mode | stat.S_IEXEC)
        pvesh = self.bin / 'pvesh'
        pvesh.write_text('#!/bin/sh\nprintf \'%s\\n\' "pvesh $*" >> "$WS_STUB_LOG"\ncat "$WS_HOST_ROOT/tasks" 2>/dev/null || echo "[]"\n')
        (self.root / 'etc/pve/storage.cfg').write_text(
            'dir: local\n\tpath /var/lib/vz\n\nlvmthin: local-lvm\n\tthinpool data\n\tvgname pve\n\nzfspool: tank\n\tpool t\n')
        (self.root / 'status').write_text('status: running\nqmpstatus: running\n')
        (self.root / 'freeze').write_text('thawed\n')
        self.source()
        self.reader()

    def conf(self, vmid, current, snapshots=None):
        text = ''.join(f'{x}\n' for x in current)
        for name, lines in (snapshots or {}).items():
            text += f'\n[{name}]\n' + ''.join(f'{x}\n' for x in lines)
        (self.root / f'etc/pve/qemu-server/{vmid}.conf').write_text(text)

    def source(self, tags='workstation', lock=None, state=None, storage='local-lvm', name=SNAP):
        disks = [f'scsi0: {storage}:vm-9490-disk-0,size=32G',
                 f'scsi1: {storage}:vm-9490-disk-1,serial={HOME},size=20G',
                 f'scsi2: {storage}:vm-109490-disk-2,serial={WORKSPACE},size=20G',
                 f'scsi4: {storage}:vm-9490-disk-9,serial=mine,size=1G']
        current = [f'tags: {tags}', *disks] + ([f'lock: {lock}'] if lock else [])
        self.conf(9490, current, {name: disks + ([f'snapstate: {state}'] if state else [])})

    def reader(self, *extra, tags='ws-reader', mark=MARK):
        key = urllib.parse.quote(f'ssh-ed25519 AAAA guest {mark}', safe='')
        self.conf(9700, [f'tags: {tags}', f'sshkeys: {key}', 'scsi0: local-lvm:vm-9700-disk-0,size=8G',
                         'scsi1: local-lvm:vm-9700-disk-1,serial=ws-cache,size=8G',
                         'ide2: local-lvm:vm-9700-cloudinit,media=cdrom', *extra])

    def run(self, *args):
        import subprocess
        p = subprocess.run([sys.executable, str(HELPER), *args], capture_output=True, text=True, env=self.env())
        try:
            return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise AssertionError(p.stderr) from None

    def calls(self, prefix=('qm ', 'lvchange ', 'pvesh ')):
        return [x for x in self.log.read_text().splitlines() if x.startswith(prefix)] if self.log.exists() else []


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Env()
        self.addCleanup(self.h.tmp.cleanup)


class SerialsTest(Base):
    def test_the_helper_looks_for_the_serials_apply_gives(self):
        text = HELPER.read_text()
        found = eval(text.split('DATA_DISKS = ', 1)[1].split('  #', 1)[0])  # noqa: S307 (our own file)
        self.assertEqual({serial: name for serial, (_, name) in found.items()},
                         {serial: name for name, (_, serial, _) in VOLUMES.items()})
        self.assertEqual({name: v[0] for name, v in GUEST_VOLUMES.items()}, {name: v[1] for name, v in VOLUMES.items()})

    def test_a_file_system_label_is_not_a_serial(self):
        self.h.conf(9490, ['tags: workstation'], {SNAP: ['scsi1: local-lvm:vm-9490-disk-1,serial=ws-home,size=20G']})
        code, out = self.h.run('snap-attach', '9490', '9700', SNAP)
        self.assertNotEqual(code, 0)
        self.assertIn('holds no data disk', out['error'])


class AttachTest(Base):
    def test_only_the_data_disks_of_the_snapshot_read_only(self):
        code, out = self.h.run('snap-attach', '9490', '9700', SNAP)
        self.assertEqual((code, out['attached']), (0, ['home', 'workspace']))
        self.assertEqual(self.h.calls(), [
            f'lvchange -ay -K pve/snap_vm-9490-disk-1_{SNAP}',
            f'qm set 9700 --scsi2 /dev/pve/snap_vm-9490-disk-1_{SNAP},ro=1,backup=0,serial=ws-snap-home',
            f'lvchange -ay -K pve/snap_vm-109490-disk-2_{SNAP}',
            f'qm set 9700 --scsi3 /dev/pve/snap_vm-109490-disk-2_{SNAP},ro=1,backup=0,serial=ws-snap-workspace'])

    def test_a_second_call_changes_nothing(self):
        self.h.run('snap-attach', '9490', '9700', SNAP)
        before = self.h.calls()
        code, out = self.h.run('snap-attach', '9490', '9700', SNAP)
        self.assertEqual((code, out['attached'], self.h.calls()), (0, ['home', 'workspace'], before))

    def refused(self, *args):
        code, out = self.h.run(*(args or ('snap-attach', '9490', '9700', SNAP)))
        self.assertEqual(code, 2, out)
        self.assertEqual(self.h.calls(), [])
        return out['error']

    def test_refusals(self):
        for name, change in (
                ('source is no workstation', lambda: self.h.source(tags='database')),
                ('source is being restored', lambda: self.h.source(tags='workstation;ws-restoring')),
                ('source is locked', lambda: self.h.source(lock='snapshot')),
                ('snapshot not finished', lambda: self.h.source(state='prepare')),
                ('no such snapshot', lambda: self.h.source(name='other')),
                ('not lvm-thin', lambda: self.h.source(storage='tank')),
                ('reader is not a reader', lambda: self.h.reader(tags='workstation')),
                ('reader is also a workstation', lambda: self.h.reader(tags='ws-reader;workstation')),
                ('snapshot of another run', lambda: self.h.reader(mark='ws-reader-' + 'f' * 32)),
                ('reader holds a workstation disk', lambda: self.h.reader(f'scsi2: local-lvm:vm-9490-disk-1,serial={HOME}')),
                ('reader holds a detached disk', lambda: self.h.reader('unused0: local-lvm:vm-9490-disk-1')),
                ('reader holds another snapshot', lambda: self.h.reader(
                    'scsi2: /dev/pve/snap_vm-9999-disk-1_ws-backup-0123456789abcdef,ro=1'))):
            with self.subTest(name):
                self.h.source()
                self.h.reader()
                change()
                self.refused()

    def test_arguments_are_names_and_numbers_only(self):
        for args in (('snap-attach', '9490', '9700', 'vzdump'), ('snap-attach', '9490', '9700', '../' + SNAP),
                     ('snap-attach', '/dev/sda', '9700', SNAP), ('snap-attach', '9490', '9490', SNAP),
                     ('snap-attach', '9490', '9700'), ('snap-detach', '9700', 'x'), ('snap-recover', '9490', SNAP)):
            with self.subTest(args):
                self.refused(*args)


class DetachTest(Base):
    def test_a_running_reader_keeps_its_disks_and_nothing_is_half_done(self):
        self.h.run('snap-attach', '9490', '9700', SNAP)
        self.h.log.unlink()
        (self.h.root / 'reader-runs').write_text('')
        code, out = self.h.run('snap-detach', '9700')
        self.assertEqual(code, 2)
        self.assertIn('shut it down', out['error'])
        self.assertEqual(self.h.calls(), ['qm status 9700 --verbose'])

    def test_removes_snapshot_disks_and_nothing_else_and_twice_is_fine(self):
        self.h.run('snap-attach', '9490', '9700', SNAP)
        self.h.log.unlink()
        code, out = self.h.run('snap-detach', '9700')
        self.assertEqual((code, out['detached']), (0, ['scsi2', 'scsi3']))
        self.assertEqual(self.h.calls(), [
            'qm status 9700 --verbose', 'qm set 9700 --delete scsi2', f'lvchange -an pve/snap_vm-9490-disk-1_{SNAP}',
            'qm set 9700 --delete scsi3', f'lvchange -an pve/snap_vm-109490-disk-2_{SNAP}'])
        self.assertEqual(self.h.run('snap-detach', '9700'), (0, {'detached': []}))

    def test_a_disk_the_reader_does_not_let_go_is_an_error(self):
        self.h.run('snap-attach', '9490', '9700', SNAP)
        (self.h.root / 'unplug-fails').write_text('')
        code, out = self.h.run('snap-detach', '9700')
        self.assertEqual(code, 1)
        self.assertNotIn('-an', ' '.join(self.h.calls()))

    def test_a_reader_that_does_not_exist_holds_nothing(self):
        self.assertEqual(self.h.run('snap-detach', '9999')[0], 0)

    def test_only_a_reader(self):
        self.assertEqual(self.h.run('snap-detach', '9490')[0], 2)


class RecoverTest(Base):
    def halted(self, **kw):
        self.h.source(lock='snapshot', state='prepare', **kw)
        (self.h.root / 'status').write_text('status: running\nqmpstatus: save-vm\n')
        (self.h.root / 'freeze').write_text('frozen\n')

    def test_a_halted_guest_is_unlocked_resumed_thawed_and_the_half_snapshot_removed(self):
        self.halted()
        (self.h.root / 'delete-fails-once').write_text('')
        code, out = self.h.run('snap-recover', '9490')
        self.assertEqual((code, out['recovered'], out['resumed'], out['thawed']), (0, True, True, True))
        did = [x for x in self.h.calls() if not x.startswith(('pvesh', 'lvs'))]
        self.assertEqual(did, ['qm unlock 9490', 'qm status 9490 --verbose', 'qm resume 9490',
                               'qm guest cmd 9490 fsfreeze-status', 'qm guest cmd 9490 fsfreeze-thaw',
                               f'qm delsnapshot 9490 {SNAP} --force', f'qm delsnapshot 9490 {SNAP} --force'])
        self.assertEqual(self.h.run('snap-recover', '9490')[1]['recovered'], False)

    def test_volumes_the_forced_removal_left_behind_are_named(self):
        self.halted()
        (self.h.root / 'volumes').write_text(
            f'  vm-9490-disk-1\n  snap_vm-9490-disk-1_{SNAP}\n  snap_vm-9999-disk-1_{SNAP}\n  snap_vm-9490-disk-1_other\n')
        code, out = self.h.run('snap-recover', '9490')
        self.assertEqual((code, out['left_volumes']), (0, [f'pve/snap_vm-9490-disk-1_{SNAP}']))
        self.assertIn('lvs --noheadings -o lv_name pve', self.h.calls(('lvs ',)))

    def test_nothing_left_is_an_empty_list(self):
        self.halted()
        self.assertEqual(self.h.run('snap-recover', '9490')[1]['left_volumes'], [])

    def test_a_running_task_is_left_alone(self):
        self.halted()
        (self.h.root / 'tasks').write_text(json.dumps([{'type': 'qmsnapshot', 'upid': 'UPID:x'}]))
        code, out = self.h.run('snap-recover', '9490')
        self.assertEqual((code, out['recovered'], out['reason']), (0, False, 'a task is still running'))
        self.assertFalse([x for x in self.h.calls() if x.startswith('qm')])

    def test_a_snapshot_of_someone_else_is_never_touched(self):
        self.halted(name='before-upgrade')
        self.assertEqual(self.h.run('snap-recover', '9490')[0], 2)
        self.assertEqual(self.h.calls(), [])

    def test_an_unlocked_vm_is_left_alone(self):
        self.assertEqual(self.h.run('snap-recover', '9490')[1]['recovered'], False)
        self.assertEqual(self.h.calls(), [])

    def test_a_stopped_vm_only_loses_lock_and_snapshot(self):
        self.halted()
        (self.h.root / 'status').write_text('status: stopped\n')
        self.assertEqual(self.h.run('snap-recover', '9490')[0], 0)
        self.assertEqual([x.split()[1] for x in self.h.calls() if x.startswith('qm')], ['unlock', 'status', 'delsnapshot'])

    def test_only_a_workstation(self):
        self.assertEqual(self.h.run('snap-recover', '9482')[0], 2)


if __name__ == '__main__':
    unittest.main()

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from workstation import apply as ops  # noqa: E402
from workstation.config import VOLUMES, ConfigError, load_config  # noqa: E402
from workstation.guest import guest_document  # noqa: E402
from workstation.plan import disk_gib, make_plan, render  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from test_guest import PROVISION, document  # noqa: E402
from test_plan import FakeHost, FakePve, KIOSK_OK, ready_vms  # noqa: E402

sys.path.insert(0, str(ROOT / 'guest'))
import volumes as guestvol  # noqa: E402

HOME_DISK = 'local-lvm:vm-9480-disk-1,serial=WSHOME,size=200G'
WORK_DISK = 'local-lvm:vm-9480-disk-2,serial=WSWORKSPACE,size=100G'
PROJECTS = [{'url': 'https://github.com/grethel-labs/workstation', 'path': 'workstation'},
            {'url': 'https://github.com/grethel-labs/opstend.git', 'path': 'grethel/opstend'}]


def with_volumes(extra=None):
    data = copy.deepcopy(EXAMPLE)
    data['workstations'][0]['volumes'] = {'home': {'size_gib': 200}, 'workspace': {'size_gib': 100}}
    data['workstations'][0]['workspace'] = {'projects': PROJECTS}
    data['workstations'][0].update(extra or {})
    return data


class VolumeConfig(unittest.TestCase):
    def test_volumes_and_workspace_load(self):
        ws = load_dict(with_volumes()).workstations[0]
        self.assertEqual(ws.volumes, {'home': 200, 'workspace': 100})
        self.assertEqual(ws.workspace.group, 'workspace')
        self.assertEqual([p.path for p in ws.workspace.projects], ['workstation', 'grethel/opstend'])
        self.assertEqual(ws.holder_vmid, 109480)

    def test_defaults_without_volumes(self):
        ws = load_dict(EXAMPLE).workstations[0]
        self.assertEqual((ws.volumes, ws.workspace), ({}, None))

    def test_workspace_volume_alone_gets_a_default_group(self):
        data = with_volumes()
        del data['workstations'][0]['workspace']
        self.assertEqual(load_dict(data).workstations[0].workspace.group, 'workspace')

    def test_bad_values_are_refused(self):
        bad = [
            {'volumes': {'home': {'size_gib': 1}}},
            {'volumes': {'home': {'size_gib': True}}},
            {'volumes': {'tmp': {'size_gib': 10}}},
            {'volumes': {'home': {}}},
            {'workspace': {'projects': [{'url': 'http://github.com/a/b', 'path': 'b'}]}},
            {'workspace': {'projects': [{'url': 'https://user:token@github.com/a/b', 'path': 'b'}]}},
            {'workspace': {'projects': [{'url': 'git@github.com:a/b.git', 'path': 'b'}]}},
            {'workspace': {'projects': [{'url': 'https://github.com/a/b', 'path': '../b'}]}},
            {'workspace': {'projects': [{'url': 'https://github.com/a/b', 'path': '/etc'}]}},
            {'workspace': {'projects': [{'url': 'https://github.com/a/b', 'path': '.ssh'}]}},
            {'workspace': {'projects': [{'url': 'https://github.com/a/b', 'path': 'x'}, {'url': 'https://github.com/a/c', 'path': 'x'}]}},
            {'workspace': {'projects': [{'url': 'https://github.com/a/b', 'path': 'x'}, {'url': 'https://github.com/a/c', 'path': 'x/y'}]}},
            {'workspace': {'group': 'anna'}},
            {'workspace': {'group': 'Bad Group'}},
            {'workspace': {'projects': [], 'extra': 1}},
        ]
        for extra in bad:
            with self.assertRaises(ConfigError, msg=extra):
                load_dict(with_volumes(extra))

    def test_guest_document(self):
        cfg = load_dict(with_volumes())
        os.environ.setdefault('WS_PW_ANNA', 'x'), os.environ.setdefault('WS_PW_BEN', 'y')
        doc = guest_document(cfg.workstations[0], cfg.provisioning)
        self.assertEqual(doc['volumes'], ['home', 'workspace'])
        self.assertEqual(doc['workspace']['projects'][0], PROJECTS[0])

    def test_guest_and_host_agree_on_the_volumes(self):
        self.assertEqual({k: (v[1], v[2]) for k, v in VOLUMES.items()},
                         {k: (v[0], v[2]) for k, v in guestvol.VOLUMES.items()})


class VolumePlan(unittest.TestCase):
    def setUp(self):
        self.cfg = load_dict(with_volumes())

    def kinds(self, plan, target='ws-games'):
        return [s.kind for s in plan.steps if s.target == target]

    def vms(self, **conf):
        vms = ready_vms()
        vms[9480]['config'].update(conf)
        return vms

    def test_disk_size(self):
        self.assertEqual(disk_gib(HOME_DISK), 200)
        self.assertEqual(disk_gib('local-lvm:vm-1-disk-1,size=512M'), 0)
        self.assertEqual(disk_gib('local-lvm:vm-1-disk-1,size=2T,serial=A'), 2048)
        self.assertIsNone(disk_gib('local-lvm:vm-1-disk-1'))

    def test_new_vm_gets_new_volumes_before_it_starts(self):
        plan = make_plan(self.cfg, FakePve(), FakeHost())
        self.assertEqual(self.kinds(plan), ['create_vm', 'set_gpu', 'attach_volume', 'attach_volume', 'start_vm', 'provision', 'keep_identity'])
        first = plan.steps[2].detail
        self.assertEqual((first['slot'], first['serial'], first['size_gib'], first['source']), ('scsi1', 'WSHOME', 200, 'new'))
        self.assertIn('attach the home volume (200 GiB, scsi1) as a new disk', render(plan, 'human'))

    def test_existing_vm_without_disks_gets_them_attached(self):
        plan = make_plan(self.cfg, FakePve(self.vms()), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan), ['attach_volume', 'attach_volume', 'provision'])

    def test_recreated_vm_takes_its_volumes_back(self):
        vms = ready_vms()
        del vms[9480]
        vms[109480] = {'status': 'stopped', 'config': {'tags': 'workstation-data', 'scsi1': HOME_DISK.replace('9480', '109480'),
                                                       'scsi2': WORK_DISK.replace('9480', '109480')}}
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        attach = [s for s in plan.steps if s.kind == 'attach_volume']
        self.assertEqual([s.detail['source'] for s in attach], ['holder', 'holder'])
        self.assertEqual(attach[0].detail['holder'], 109480)
        self.assertEqual(plan.problems, [])
        self.assertNotIn('resize_volume', self.kinds(plan))

    def test_everything_in_place(self):
        plan = make_plan(self.cfg, FakePve(self.vms(scsi1=HOME_DISK, scsi2=WORK_DISK)), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan), ['provision'])

    def test_grow_but_never_shrink(self):
        plan = make_plan(self.cfg, FakePve(self.vms(scsi1=HOME_DISK.replace('200G', '100G'), scsi2=WORK_DISK)),
                         FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan), ['resize_volume', 'provision'])
        self.assertEqual(plan.steps[0].detail['size_gib'], 200)
        plan = make_plan(self.cfg, FakePve(self.vms(scsi1=HOME_DISK.replace('200G', '300G'), scsi2=WORK_DISK)),
                         FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan), ['provision'])
        self.assertTrue(any('never shrunk' in p for p in plan.problems))

    def test_foreign_disk_in_the_slot_is_a_problem(self):
        plan = make_plan(self.cfg, FakePve(self.vms(scsi1='local-lvm:vm-9480-disk-5,size=10G', scsi2=WORK_DISK)),
                         FakeHost(kiosk=KIOSK_OK))
        self.assertTrue(any('not the home volume' in p for p in plan.problems))
        self.assertNotIn('attach_volume', self.kinds(plan))

    def test_foreign_holder_vm_is_a_problem(self):
        vms = self.vms()
        vms[109480] = {'status': 'running', 'config': {'tags': 'database'}}
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertTrue(any('not the volume holder' in p for p in plan.problems))
        self.assertNotIn('attach_volume', self.kinds(plan))

    def test_no_volumes_no_steps(self):
        plan = make_plan(load_dict(EXAMPLE), FakePve(ready_vms()), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual([s.kind for s in plan.steps], ['provision', 'provision'])


class RecordingPve:
    def __init__(self, vms):
        self.vms, self.calls = vms, []

    def vm(self, vmid):
        v = self.vms.get(vmid)
        return None if v is None else {'status': v['status']}

    def vm_config(self, vmid):
        return dict(self.vms[vmid]['config'])

    def set_config(self, vmid, **o):
        self.calls.append(('set_config', vmid, o))

    def resize_disk(self, vmid, slot, gib):
        self.calls.append(('resize', vmid, slot, gib))

    def move_disk(self, vmid, slot, target, target_slot):
        self.calls.append(('move', vmid, slot, target, target_slot))
        if slot in self.vms.get(vmid, {}).get('config', {}):
            self.vms[target]['config'][target_slot] = self.vms[vmid]['config'].pop(slot)

    def create_holder(self, vmid, name):
        self.calls.append(('holder', vmid, name))
        self.vms[vmid] = {'status': 'stopped', 'config': {'tags': 'workstation-data'}}

    def shutdown(self, vmid):
        self.calls.append(('shutdown', vmid))
        self.vms[vmid]['status'] = 'stopped'

    def destroy(self, vmid):
        self.calls.append(('destroy', vmid))
        del self.vms[vmid]


LIB_DISK = 'local-lvm:vm-9480-disk-3,serial=WSLIBRARY,size=500G'


class LibraryVolume(unittest.TestCase):
    def cfg(self, **volumes):
        data = with_volumes()
        data['workstations'][0]['volumes'].update(volumes)
        return load_dict(data)

    def test_library_loads_and_gets_its_own_slot(self):
        cfg = self.cfg(library={'size_gib': 500})
        self.assertEqual(cfg.workstations[0].volumes['library'], 500)
        plan = make_plan(cfg, FakePve(), FakeHost())
        attach = [s.detail for s in plan.steps if s.kind == 'attach_volume']
        self.assertEqual([(d['volume'], d['slot'], d['serial']) for d in attach][-1], ('library', 'scsi3', 'WSLIBRARY'))

    def test_without_library_an_existing_workstation_has_nothing_to_do(self):
        vms = ready_vms()
        vms[9480]['config'].update(scsi1=HOME_DISK, scsi2=WORK_DISK)
        plan = make_plan(self.cfg(), FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual([s.kind for s in plan.steps if s.target == 'ws-games'], ['provision'])
        os.environ.setdefault('WS_PW_ANNA', 'x'), os.environ.setdefault('WS_PW_BEN', 'y')
        cfg = self.cfg()
        self.assertEqual(guest_document(cfg.workstations[0], cfg.provisioning)['volumes'], ['home', 'workspace'])

    def test_destroy_keeps_the_library_with_the_holder(self):
        pve = RecordingPve({9480: {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'scsi3': LIB_DISK}}})
        ops.destroy(self.cfg(library={'size_gib': 500}), pve, None, False)
        self.assertIn(('move', 9480, 'scsi3', 109480, 'scsi3'), pve.calls)

    def test_no_user_is_called_shared_beside_the_shared_library_folder(self):
        data = with_volumes()
        data['workstations'][0]['volumes']['library'] = {'size_gib': 500}
        data['workstations'][0]['users'][1]['name'] = 'shared'
        with self.assertRaises(ConfigError):
            load_dict(data)

    def test_library_alone_keeps_the_workspace_group_name_free(self):
        data = copy.deepcopy(EXAMPLE)
        data['workstations'][0]['volumes'] = {'library': {'size_gib': 500}}
        data['workstations'][0]['users'][1]['name'] = 'workspace'
        with self.assertRaises(ConfigError):
            load_dict(data)


UNUSED = 'local-lvm:vm-9480-disk-3'


class DetachedDisks(unittest.TestCase):
    """A disk taken off the VM (unusedN) holds somebody's data: nothing replaces it and nothing deletes it."""

    def setUp(self):
        self.cfg = load_dict(with_volumes())

    def plan(self, **conf):
        vms = ready_vms()
        vms[9480]['config'].update(conf)
        return make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))

    def test_no_new_empty_disk_beside_a_detached_one(self):
        plan = self.plan(scsi1=HOME_DISK, unused0=UNUSED)
        self.assertNotIn('attach_volume', [s.kind for s in plan.steps])
        (problem,) = plan.problems
        for part in ('unused0', UNUSED, 'workspace', 'serial=WSWORKSPACE'):
            self.assertIn(part, problem)

    def test_nothing_changes_when_every_volume_is_attached(self):
        plan = self.plan(scsi1=HOME_DISK, scsi2=WORK_DISK, unused0=UNUSED)
        self.assertEqual((plan.problems, [s.kind for s in plan.steps if s.target == 'ws-games']), ([], ['provision']))

    def test_a_detached_disk_on_the_holder_counts_too(self):
        vms = ready_vms()
        del vms[9480]
        vms[109480] = {'status': 'stopped', 'config': {'tags': 'workstation-data', 'scsi1': HOME_DISK, 'unused0': UNUSED}}
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertTrue(plan.problems)
        self.assertEqual([s.detail['volume'] for s in plan.steps if s.kind == 'attach_volume'], ['home'])

    def world(self, **conf):
        return RecordingPve({9480: {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'scsi1': HOME_DISK, **conf}}})

    def test_destroy_refuses_before_anything_is_touched(self):
        pve = self.world(unused0=UNUSED)
        with self.assertRaisesRegex(ops.ApplyError, 'unused0'):
            ops.destroy(self.cfg, pve, None, False)
        self.assertEqual(pve.calls, [])

    def test_destroy_with_delete_volumes_names_them_and_deletes(self):
        pve, said = self.world(unused0=UNUSED), []
        self.assertEqual(ops.destroy(self.cfg, pve, None, False, delete_volumes=True, say=said.append), ['ws-games'])
        self.assertIn(UNUSED, said[0])
        self.assertIn(('destroy', 9480), pve.calls)


class VolumeSchema(unittest.TestCase):
    def test_the_schema_describes_every_volume_and_the_workspace(self):
        props = json.loads((ROOT / 'config/schema.json').read_text())['properties']['workstations']['items']['properties']
        self.assertEqual(set(props['volumes']['properties']), set(VOLUMES))
        self.assertEqual(set(props['workspace']['properties']), {'group', 'projects'})


class VolumeApply(unittest.TestCase):
    def setUp(self):
        self.cfg = load_dict(with_volumes())

    def run_step(self, kind, **detail):
        pve = RecordingPve({})
        pve.vms[109480] = {'status': 'stopped', 'config': {}}
        ops._run_step(self.cfg, ops.Step(kind, 'ws-games', detail), pve, None, None, {}, 1)
        return pve.calls

    def test_attach_new_and_held_and_resize(self):
        d = {'vmid': 9480, 'slot': 'scsi1', 'serial': 'WSHOME', 'size_gib': 200, 'holder': 109480}
        self.assertEqual(self.run_step('attach_volume', source='new', **d),
                         [('set_config', 9480, {'scsi1': 'local-lvm:200,serial=WSHOME'})])
        self.assertEqual(self.run_step('attach_volume', source='holder', **d), [('move', 109480, 'scsi1', 9480, 'scsi1')])
        self.assertEqual(self.run_step('resize_volume', vmid=9480, slot='scsi1', size_gib=300), [('resize', 9480, 'scsi1', 300)])

    def test_the_apply_result_says_where_programs_keep_their_data(self):
        class Guest:
            def wait_ready(self): pass

            def provision(self, *a, **k):
                return {'library': {'anna': {'ollama': 'library: x'}}, 'library_note': 'still attached'}
        results = {}
        with mock.patch.object(ops, 'refresh_bookmarks', return_value={}), mock.patch.object(ops, 'host_timezone', return_value=None):
            ops._run_step(self.cfg, ops.Step('provision', 'ws-games', {}), None, None, lambda ws: Guest(), results, 1)
        self.assertEqual(results['ws-games']['library'], {'anna': {'ollama': 'library: x'}})
        self.assertEqual(results['ws-games']['library_note'], 'still attached')

    def world(self):
        return RecordingPve({9480: {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'scsi0': 'x,size=64G',
                                                                    'scsi1': HOME_DISK, 'scsi2': WORK_DISK}}})

    def test_destroy_keeps_the_volumes_with_a_holder(self):
        pve = self.world()
        self.assertEqual(ops.destroy(self.cfg, pve, None, False), ['ws-games'])
        self.assertEqual(pve.calls, [('shutdown', 9480), ('holder', 109480, 'ws-games-data'),
                                     ('move', 9480, 'scsi1', 109480, 'scsi1'), ('move', 9480, 'scsi2', 109480, 'scsi2'),
                                     ('destroy', 9480)])
        self.assertEqual(pve.vms[109480]['config']['scsi1'], HOME_DISK)

    def test_destroy_with_delete_volumes_removes_the_holder_too(self):
        pve = self.world()
        pve.vms[109480] = {'status': 'stopped', 'config': {'tags': 'workstation-data', 'scsi1': 'old'}}
        ops.destroy(self.cfg, pve, None, False, delete_volumes=True)
        self.assertEqual(pve.calls, [('shutdown', 9480), ('destroy', 9480), ('destroy', 109480)])

    def test_destroy_refuses_when_the_holder_slot_is_taken(self):
        pve = self.world()
        pve.vms[109480] = {'status': 'stopped', 'config': {'tags': 'workstation-data', 'scsi1': 'old'}}
        with self.assertRaises(ops.ApplyError):
            ops.destroy(self.cfg, pve, None, False)
        self.assertNotIn(('destroy', 9480), pve.calls)
        self.assertIn(9480, pve.vms)

    def test_destroy_refuses_a_foreign_holder(self):
        pve = self.world()
        pve.vms[109480] = {'status': 'running', 'config': {'tags': 'database'}}
        with self.assertRaises(ops.ApplyError):
            ops.destroy(self.cfg, pve, None, False, delete_volumes=True)
        self.assertIn(109480, pve.vms)


class GuestVolumes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'root'
        self.log = Path(self.tmp.name) / 'commands.log'

    def tearDown(self):
        self.tmp.cleanup()

    def provision(self, doc):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        p = subprocess.run([sys.executable, str(PROVISION), 'apply'], input=json.dumps(doc), capture_output=True, text=True, env=env)
        return p

    def argvs(self):
        return [json.loads(line)['argv'] for line in self.log.read_text().splitlines()]

    def test_validation(self):
        for extra in ({'volumes': ['tmp']}, {'volumes': ['home', 'home']}, {'workspace': {'group': 'x y'}},
                      {'workspace': {'group': 'workspace', 'projects': [{'url': 'http://a/b', 'path': 'b'}]}},
                      {'workspace': {'group': 'workspace', 'projects': [{'url': 'https://a.example/b', 'path': '../b'}]}}):
            p = self.provision(document(**extra))
            self.assertEqual(p.returncode, 2, extra)

    def test_new_volumes_are_formatted_labeled_and_mounted(self):
        (self.root / 'home/wsadmin').mkdir(parents=True)
        (self.root / 'etc').mkdir()
        (self.root / 'etc/fstab').write_text('UUID=1 / ext4 defaults 0 1\n')
        p = self.provision(document(volumes=['home', 'workspace'], workspace={'group': 'workspace', 'projects': []}))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        mk = [c for c in cmds if c[0] == 'mkfs.ext4']
        self.assertEqual([c[2:4] for c in mk], [['-L', 'ws-home'], ['-L', 'ws-workspace']])
        fstab = (self.root / 'etc/fstab').read_text()
        self.assertIn('UUID=1 / ext4 defaults 0 1', fstab)
        self.assertIn('LABEL=ws-home /home ext4 defaults,nofail', fstab)
        self.assertIn('LABEL=ws-workspace /workspace ext4 defaults,nofail', fstab)
        # /home had data (the service user): it is copied and verified, then the volume is mounted over it
        rsync = [c for c in cmds if c[0] == 'rsync']
        self.assertEqual(rsync[0][:3], ['rsync', '-aHAX', '--numeric-ids'])
        self.assertIn('-aHAXn', rsync[1][1])
        self.assertLess(cmds.index(rsync[0]), cmds.index(['mount', '/home']))
        self.assertIn(['mount', '/workspace'], cmds)
        self.assertEqual(len(rsync), 2)  # /workspace was empty: nothing to copy
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])['volumes']['home']['migrated'], True)
        # users are created after /home is mounted
        self.assertLess(cmds.index(['mount', '/home']), next(i for i, c in enumerate(cmds) if c[0] == 'useradd'))

    def test_reattached_volume_is_not_overwritten(self):
        (self.root / 'home/wsadmin').mkdir(parents=True)
        staging = self.root / 'mnt/ws-volume-new'
        staging.mkdir(parents=True)
        (staging / '.workstation-volume').write_text('complete\n')
        p = self.provision(document(volumes=['home']))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rsync = [c for c in self.argvs() if c[0] == 'rsync']
        self.assertEqual(len(rsync), 1)  # only the service user's home, so SSH keeps working
        self.assertTrue(rsync[0][-2].endswith('/home/wsadmin/'))
        self.assertNotIn('--delete', rsync[0])
        self.assertTrue(json.loads(p.stdout.strip().splitlines()[-1])['volumes']['home']['reattached'])

    def test_users_keep_the_ids_that_own_their_home(self):
        home = self.root / 'home/anna'
        home.mkdir(parents=True)
        p = self.provision(document())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        add = [c for c in self.argvs() if c[0] == 'useradd' and c[-1] == 'anna'][0]
        other = [c for c in self.argvs() if c[0] == 'useradd' and c[-1] == 'ben'][0]
        self.assertNotIn('-u', other)
        uid = os.stat(home).st_uid
        if uid >= 1000:
            self.assertEqual(add[add.index('-u') + 1], str(uid))
            self.assertIn(['groupadd', '-g', str(os.stat(home).st_gid), 'anna'], self.argvs())

    def test_workspace_group_keeps_the_id_of_the_volume(self):
        (self.root / 'workspace').mkdir(parents=True)
        gid = os.stat(self.root / 'workspace').st_gid
        p = self.provision(document(workspace={'group': 'workspace', 'projects': []}))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        want = str(gid if gid >= 1000 else 2500)
        self.assertIn(['groupadd', '-f', '-g', want, 'workspace'], self.argvs())

    def test_library_mount_point_is_not_writable_without_its_disk(self):
        p = self.provision(document(volumes=['library']))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        self.assertIn(['chattr', '+i', '/library'], cmds)
        self.assertLess(cmds.index(['chattr', '+i', '/library']), cmds.index(['mount', '/library']))
        self.assertIn('LABEL=ws-library /library ext4 defaults,nofail', (self.root / 'etc/fstab').read_text())

    def test_library_folders_belong_to_the_person_and_the_group(self):
        p = self.provision(document(volumes=['library']))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        for name in ('anna', 'ben', 'carl'):
            self.assertIn(['install', '-d', '-o', name, '-g', name, '-m', '0750', f'/library/{name}'], cmds)
            self.assertIn(['usermod', '-aG', 'workspace', name], cmds)
        self.assertIn(['install', '-d', '-g', 'workspace', '-m', '2775', '/library/shared'], cmds)
        self.assertTrue(any(c[:2] == ['setfacl', '-m'] and c[-1] == '/library/shared' for c in cmds))
        self.assertLess(cmds.index(['mount', '/library']), cmds.index(['install', '-d', '-g', 'workspace', '-m', '2775', '/library/shared']))

    def test_users_keep_the_ids_that_own_their_library(self):
        folder = self.root / 'library/anna'
        folder.mkdir(parents=True)
        p = self.provision(document(volumes=['library']))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        add = [c for c in self.argvs() if c[0] == 'useradd' and c[-1] == 'anna'][0]
        uid = os.stat(folder).st_uid
        if uid >= 1000:
            self.assertEqual(add[add.index('-u') + 1], str(uid))

    def test_without_library_nothing_touches_it(self):
        p = self.provision(document(volumes=['home']))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(any('/library' in ' '.join(c) for c in self.argvs()))

    def test_no_volumes_changes_nothing(self):
        p = self.provision(document())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(any(c[0] in ('mkfs.ext4', 'rsync') for c in self.argvs()))
        self.assertNotIn('LABEL=', (self.root / 'etc/fstab').read_text() if (self.root / 'etc/fstab').exists() else '')

    def test_workspace_group_acl_and_projects(self):
        projects = [{'url': 'https://github.com/grethel-labs/workstation', 'path': 'workstation'},
                    {'url': 'https://github.com/grethel-labs/opstend', 'path': 'grethel/opstend'}]
        p = self.provision(document(workspace={'group': 'workspace', 'projects': projects}))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        self.assertIn(['groupadd', '-f', '-g', '2500', 'workspace'], cmds)
        for name in ('anna', 'ben', 'carl', 'wsadmin'):
            self.assertIn(['usermod', '-aG', 'workspace', name], cmds)
        self.assertIn(['chmod', '2775', '/workspace'], cmds)
        acl = next(c for c in cmds if c[:2] == ['setfacl', '-m'])
        self.assertEqual(acl[2], 'g:workspace:rwx,d:u::rwx,d:g::rwx,d:g:workspace:rwx,d:o::r-x')
        self.assertIn(['git', 'config', '--system', '--add', 'safe.directory', '/workspace/*'], cmds)
        clones = [c for c in cmds if 'clone' in c]
        self.assertEqual([c[-2:] for c in clones], [[projects[0]['url'], '/workspace/workstation'],
                                                    [projects[1]['url'], '/workspace/grethel/opstend']])
        self.assertTrue(all(c[:2] == ['env', 'GIT_TERMINAL_PROMPT=0'] for c in clones))  # never ask for a password
        self.assertIn(['install', '-d', '-m', '2775', '-g', 'workspace', '/workspace/grethel'], cmds)
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])['workspace'], {'workstation': 'cloned', 'grethel/opstend': 'cloned'})

    def test_existing_project_is_left_alone(self):
        (self.root / 'workspace/workstation/.git').mkdir(parents=True)
        p = self.provision(document(workspace={'group': 'workspace', 'projects': [
            {'url': 'https://github.com/grethel-labs/workstation', 'path': 'workstation'}]}))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(any('clone' in c for c in self.argvs()))
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])['workspace'], {'workstation': 'present'})

    def test_fstab_merge_is_idempotent(self):
        once = guestvol.merge_fstab('UUID=1 / ext4 defaults 0 1\n', ['home', 'workspace'])
        self.assertEqual(guestvol.merge_fstab(once, ['home', 'workspace']), once)
        self.assertEqual(once.count('LABEL=ws-home'), 1)

    def test_device_lookup(self):
        data = {'blockdevices': [{'path': '/dev/sda', 'serial': None}, {'path': '/dev/sdb', 'serial': 'WSHOME'}]}
        self.assertEqual(guestvol.device_for(data, 'WSHOME'), '/dev/sdb')
        self.assertIsNone(guestvol.device_for(data, 'WSWORKSPACE'))


if __name__ == '__main__':
    unittest.main()

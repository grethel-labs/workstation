import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation.config import load_config  # noqa: E402
from workstation.plan import make_plan, render  # noqa: E402

VENUS_ARGS = ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,'
              'blob=on,hostmem=4096M,venus=on')
GUARD = 'local:snippets/workstation-gpu-guard'
# The network Proxmox reports for VMs created from examples/config.json (it adds the MAC).
NET_GAMES = {'net0': 'virtio=BC:24:11:12:34:56,bridge=vmbr0', 'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1', 'nameserver': '10.0.0.1'}
NET_OFFICE = {'net0': 'virtio=BC:24:11:12:34:57,bridge=vmbr0', 'ipconfig0': 'ip=10.0.0.81/24,gw=10.0.0.1', 'nameserver': '10.0.0.1'}


class FakePve:
    def __init__(self, vms=None, mem_free_mib=60000):
        self.vms = vms or {}
        self.mem_free_mib = mem_free_mib
        self.writes = 0

    def vm(self, vmid):
        v = self.vms.get(vmid)
        return None if v is None else {'status': v['status']}

    def vm_config(self, vmid):
        return dict(self.vms[vmid]['config'])

    def get(self, path, **params):
        return {'memory': {'available': self.mem_free_mib * 1048576, 'free': self.mem_free_mib * 1048576}}


class FakeHost:
    def __init__(self, gtt_free=30000, mem=60000, kiosk=None, prepared=True):
        self._facts = {'gtt_total_mib': 61440, 'gtt_used_mib': 61440 - gtt_free, 'mem_available_mib': mem,
                       'prepared': prepared}
        self._kiosk = kiosk or {'active': False, 'address': None, 'connectors': [], 'resolution': None, 'fps': None}

    def facts(self):
        return self._facts

    def kiosk_status(self):
        return self._kiosk


def ready_vms():
    return {
        9480: {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'vga': 'none', 'args': VENUS_ARGS, 'hookscript': GUARD,
                                               'cores': 8, 'memory': '8192', **NET_GAMES}},
        9481: {'status': 'running', 'config': {'tags': 'workstation', 'ciupgrade': 0, 'vga': 'virtio-gl,memory=256', 'hookscript': GUARD,
                                               'cores': 4, 'memory': '6144', **NET_OFFICE}},
    }


KIOSK_OK = {'active': True, 'address': '10.0.0.80', 'connectors': ['HDMI-A-1'], 'resolution': '1920x1080', 'fps': 60}


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / 'examples/config.json')

    def kinds(self, plan, target=None):
        return [s.kind for s in plan.steps if target is None or s.target == target]

    def test_empty_host(self):
        plan = make_plan(self.cfg, FakePve(), FakeHost())
        self.assertEqual(self.kinds(plan, 'ws-games'), ['create_vm', 'set_gpu', 'start_vm', 'provision', 'keep_identity'])
        self.assertEqual(self.kinds(plan, 'ws-office'), ['create_vm', 'set_gpu', 'start_vm', 'provision', 'keep_identity'])
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_pair', 'kiosk_set'])
        self.assertEqual(plan.problems, [])

    def test_unprepared_host_is_prepared_first(self):
        plan = make_plan(self.cfg, FakePve(ready_vms()), FakeHost(kiosk=KIOSK_OK, prepared=False))
        self.assertEqual(self.kinds(plan), ['prepare_host', 'provision', 'provision'])
        self.assertIn('prepare the host', render(plan, 'human'))

    def test_recreated_kiosk_workstation_is_paired_again(self):
        vms = ready_vms()
        del vms[9480]
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_pair', 'kiosk_set'])

    def test_everything_in_place(self):
        plan = make_plan(self.cfg, FakePve(ready_vms()), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan), ['provision', 'provision'])

    def test_gpu_drift(self):
        vms = ready_vms()
        vms[9480]['config']['args'] = VENUS_ARGS.replace('4096M', '2048M')
        vms[9481]['config'].pop('hookscript')
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan, 'ws-games'), ['set_gpu', 'provision'])
        self.assertTrue(plan.steps[0].detail['restart'])
        self.assertEqual(self.kinds(plan, 'ws-office'), ['set_gpu', 'provision'])

    def test_stopped_vm_started(self):
        vms = ready_vms()
        vms[9481]['status'] = 'stopped'
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan, 'ws-office'), ['start_vm', 'provision'])

    def test_foreign_vm_is_a_problem(self):
        vms = ready_vms()
        vms[9480]['config']['tags'] = 'database'
        plan = make_plan(self.cfg, FakePve(vms), FakeHost(kiosk=KIOSK_OK))
        self.assertTrue(any('9480' in p and 'workstation' in p for p in plan.problems))
        self.assertNotIn('ws-games', [s.target for s in plan.steps])

    def test_kiosk_retarget_and_off(self):
        other = dict(KIOSK_OK, address='10.0.0.81')
        plan = make_plan(self.cfg, FakePve(ready_vms()), FakeHost(kiosk=other))
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_pair', 'kiosk_set'])
        moved = dict(KIOSK_OK, connectors=['DP-1'])
        plan = make_plan(self.cfg, FakePve(ready_vms()), FakeHost(kiosk=moved))
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_set'])
        cfg = replace(self.cfg, host_display=None)
        plan = make_plan(cfg, FakePve(ready_vms()), FakeHost(kiosk=KIOSK_OK))
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_off'])
        plan = make_plan(cfg, FakePve(ready_vms()), FakeHost())
        self.assertEqual(self.kinds(plan, 'host'), [])

    def test_kiosk_of_another_configuration_is_left_alone(self):
        """A configuration without host_display (the workstation) does not take the display from another (the TV)."""
        cfg = replace(self.cfg, host_display=None)
        tv = dict(KIOSK_OK, address='10.0.0.99', mode='direct', vmid=9499)
        plan = make_plan(cfg, FakePve(ready_vms()), FakeHost(kiosk=tv))
        self.assertEqual(self.kinds(plan, 'host'), [])

    def test_budget_problem(self):
        plan = make_plan(self.cfg, FakePve(), FakeHost(gtt_free=5000))
        self.assertEqual(len(plan.problems), 1)
        self.assertIn('GPU memory', plan.problems[0])

    def test_running_vms_not_counted_again(self):
        plan = make_plan(self.cfg, FakePve(ready_vms()), FakeHost(gtt_free=100, mem=100, kiosk=KIOSK_OK))
        self.assertEqual(plan.problems, [])

    def test_without_host_channel_uses_node_memory(self):
        cfg = replace(self.cfg, workstations=[self.cfg.workstations[1]], host_display=None,
                      proxmox=replace(self.cfg.proxmox, host_channel=None))
        plan = make_plan(cfg, FakePve(mem_free_mib=8000), None)
        self.assertEqual(self.kinds(plan), ['create_vm', 'start_vm', 'provision', 'keep_identity'])
        self.assertIn('memory', plan.problems[0])

    def test_render_hides_secrets(self):
        os.environ['WS_PW_ANNA'] = 'MARKER-SECRET-123'
        try:
            plan = make_plan(self.cfg, FakePve(), FakeHost())
            for fmt in ('json', 'human'):
                text = render(plan, fmt)
                self.assertNotIn('MARKER-SECRET-123', text)
            data = json.loads(render(plan, 'json'))
            self.assertEqual(data['steps'][0], {'kind': 'create_vm', 'target': 'ws-games',
                                                'detail': {'vmid': 9480, 'cores': 8, 'memory_mib': 8192, 'disk_gib': 64}})
            self.assertIn('create VM 9480', render(plan, 'human'))
        finally:
            del os.environ['WS_PW_ANNA']


SPICE_ARGS = ('-device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,blob=on,hostmem=2048M,venus=on,xres=3840,yres=2160 '
              '-spice unix=on,addr=/run/workstation/spice-9481.sock,disable-ticketing=on,gl=on,'
              'rendernode=/dev/dri/renderD128')


class ProfilePlanTest(unittest.TestCase):
    """The TV of the spec: ws-office becomes a TV shown directly on the host's HDMI."""

    def setUp(self):
        base = load_config(ROOT / 'examples/config.json')
        office = base.workstations[1]
        tv = replace(office, reserved_cores=2, memory_min_mib=4096, session='tv',
                     gpu=replace(office.gpu, profile='venus', hostmem_mib=2048),
                     usb=replace(office.usb, host_devices=['248a:8208', '4842:0001']))
        self.cfg = replace(base, workstations=[base.workstations[0], tv],
                           host_display=replace(base.host_display, workstation='ws-office', mode='direct',
                                                resolution='3840x2160'))
        self.host = FakeHost(kiosk=dict(KIOSK_OK, address='10.0.0.81', resolution='3840x2160', mode='direct', vmid=9481))
        self.host._facts['render_node'] = '/dev/dri/renderD128'

    def ready(self):
        vms = ready_vms()
        vms[9481]['config'].update(vga='none', args=SPICE_ARGS, audio0='device=ich9-intel-hda,driver=spice',
                                   balloon='4096', cpuunits='2000', usb0='host=248a:8208', usb1='host=4842:0001')
        return vms

    def kinds(self, plan, target=None):
        return [s.kind for s in plan.steps if target is None or s.target == target]

    def test_create_with_direct_display_and_usb(self):
        plan = make_plan(self.cfg, FakePve(), FakeHost())
        self.assertEqual(self.kinds(plan, 'ws-office'), ['create_vm', 'set_gpu', 'set_usb', 'start_vm', 'provision', 'keep_identity'])
        gpu = next(s for s in plan.steps if s.kind == 'set_gpu' and s.target == 'ws-office').detail
        self.assertEqual((gpu['display'], gpu['resolution']), ('spice', '3840x2160'))
        create = plan.steps[[s.target for s in plan.steps].index('ws-office')].detail
        self.assertEqual((create['reserved_cores'], create['memory_min_mib']), (2, 4096))
        self.assertIn('create VM 9481 (4 cores, 2 of them reserved, 6144 MiB, at least 4096 MiB', render(plan, 'human'))
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_set'])  # no Moonlight pairing in direct mode

    def test_in_place(self):
        plan = make_plan(self.cfg, FakePve(self.ready()), self.host)
        self.assertEqual(self.kinds(plan), ['provision', 'provision'])

    def test_resource_drift(self):
        vms = self.ready()
        vms[9481]['config'].update(cpuunits='100', memory='4096')
        plan = make_plan(self.cfg, FakePve(vms), self.host)
        self.assertEqual(self.kinds(plan, 'ws-office'), ['set_resources', 'provision'])
        step = next(s for s in plan.steps if s.kind == 'set_resources')
        self.assertEqual(step.detail['options'], {'cores': 4, 'memory': 6144, 'balloon': 4096, 'cpuunits': 2000})

    def test_usb_removed_when_list_empties(self):
        cfg = replace(self.cfg, workstations=[self.cfg.workstations[0],
                                              replace(self.cfg.workstations[1], usb=replace(self.cfg.workstations[1].usb, host_devices=[]))])
        plan = make_plan(cfg, FakePve(self.ready()), self.host)
        step = next(s for s in plan.steps if s.kind == 'set_usb')
        self.assertEqual(step.detail['devices'], [])

    def test_kiosk_mode_change_retargets_without_pairing(self):
        host = FakeHost(kiosk=dict(KIOSK_OK, address='10.0.0.81', resolution='3840x2160', mode='stream', vmid=None))
        host._facts['render_node'] = '/dev/dri/renderD128'
        plan = make_plan(self.cfg, FakePve(self.ready()), host)
        self.assertEqual(self.kinds(plan, 'host'), ['kiosk_set'])
        self.assertEqual(plan.steps[-1].detail['mode'], 'direct')
        self.assertEqual(plan.steps[-1].detail['vmid'], 9481)


if __name__ == '__main__':
    unittest.main()

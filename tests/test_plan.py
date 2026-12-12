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
        9480: {'status': 'running', 'config': {'tags': 'workstation', 'vga': 'none', 'args': VENUS_ARGS, 'hookscript': GUARD}},
        9481: {'status': 'running', 'config': {'tags': 'workstation', 'vga': 'virtio-gl,memory=256', 'hookscript': GUARD}},
    }


KIOSK_OK = {'active': True, 'address': '10.0.0.80', 'connectors': ['HDMI-A-1'], 'resolution': '1920x1080', 'fps': 60}


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / 'examples/config.json')

    def kinds(self, plan, target=None):
        return [s.kind for s in plan.steps if target is None or s.target == target]

    def test_empty_host(self):
        plan = make_plan(self.cfg, FakePve(), FakeHost())
        self.assertEqual(self.kinds(plan, 'ws-games'), ['create_vm', 'set_gpu', 'start_vm', 'provision'])
        self.assertEqual(self.kinds(plan, 'ws-office'), ['create_vm', 'set_gpu', 'start_vm', 'provision'])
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
        self.assertEqual(self.kinds(plan), ['create_vm', 'start_vm', 'provision'])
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


if __name__ == '__main__':
    unittest.main()

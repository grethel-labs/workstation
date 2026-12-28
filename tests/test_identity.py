"""A network change makes cloud-init treat the VM as new: its SSH host keys stay and it upgrades nothing then."""
import json
import unittest
from dataclasses import replace

from test_cli import ROOT, World
from test_config import EXAMPLE, load_dict
from test_network import env, ready, two_nic_config
from workstation.apply import apply
from workstation.config import ConfigError, load_config
from workstation.guest import guest_document
from workstation.plan import describe, make_plan


class Identity(unittest.TestCase):
    def setUp(self):
        env()

    def world(self, **older):
        w = World()
        w.prepared = True
        w.vms = ready({})
        for conf in (vm['config'] for vm in w.vms.values()):
            conf.pop('ciupgrade', None)  # set up before this existed
        kept = w.guest

        class Guest(kept):
            def keep_host_keys(self):
                w.calls.append(('keep_host_keys', self.ws.name))
        w.guest = Guest
        return w

    def cfg(self, two=False):
        return replace(two_nic_config() if two else load_config(ROOT / 'examples/config.json'), host_display=None)

    def test_an_existing_vm_is_prepared_before_its_network_changes_and_without_a_restart(self):
        w, cfg = self.world(), self.cfg(two=True)
        plan = make_plan(cfg, w.pve, w.host)
        kinds = [s.kind for s in plan.steps if s.target == 'ws-games']
        self.assertEqual(kinds, ['keep_identity', 'set_network', 'provision'])
        self.assertIn('keeps its SSH host keys', describe(plan.steps[0]))
        apply(cfg, plan, w.pve, w.host, w.guest)
        self.assertEqual(w.calls[:2], [('keep_host_keys', 'ws-games'), ('set_config', 9480, {'ciupgrade': 0})])
        self.assertNotIn(('forget_host_key', 'ws-games'), w.calls)  # the key stays: nothing is forgotten
        again = make_plan(cfg, w.pve, w.host)
        self.assertNotIn('keep_identity', [s.kind for s in again.steps])

    def test_it_is_a_step_of_its_own_and_restarts_nothing(self):
        w, cfg = self.world(), self.cfg()
        apply(cfg, make_plan(cfg, w.pve, w.host), w.pve, w.host, w.guest)
        self.assertNotIn('shutdown', [c[0] for c in w.calls])

    def test_a_stopped_vm_is_prepared_after_its_setup_so_that_the_change_renews_no_keys_twice(self):
        w, cfg = self.world(), self.cfg(two=True)
        w.vms[9480]['status'] = 'stopped'
        plan = make_plan(cfg, w.pve, w.host)
        kinds = [s.kind for s in plan.steps if s.target == 'ws-games']
        self.assertEqual(kinds, ['set_network', 'start_vm', 'provision', 'keep_identity'])
        apply(cfg, plan, w.pve, w.host, w.guest)
        self.assertNotIn(('keep_host_keys', 'ws-games'), w.calls)  # the setup wrote it
        self.assertLess(w.calls.index(('provision', 'ws-games')), w.calls.index(('set_config', 9480, {'ciupgrade': 0})))
        # cloud-init renews the keys at this start: the guest had not heard yet
        self.assertIn(('forget_host_key', 'ws-games'), w.calls)

    def test_a_prepared_vm_that_is_stopped_keeps_its_trusted_key(self):
        w, cfg = self.world(), self.cfg(two=True)
        w.vms[9480]['status'] = 'stopped'
        w.vms[9480]['config']['ciupgrade'] = 0
        apply(cfg, make_plan(cfg, w.pve, w.host), w.pve, w.host, w.guest)
        self.assertNotIn(('forget_host_key', 'ws-games'), w.calls)

    def test_a_new_vm_upgrades_at_its_first_start_and_not_later(self):
        w = self.world()
        w.vms = {}
        cfg = self.cfg()
        plan = make_plan(cfg, w.pve, w.host)
        kinds = [s.kind for s in plan.steps if s.target == 'ws-games']
        self.assertGreater(kinds.index('keep_identity'), kinds.index('provision'))

class CrashDumps(unittest.TestCase):
    def test_the_setting_is_off_unless_set_and_reaches_the_guest(self):
        env()
        data = json.loads(json.dumps(EXAMPLE))
        ws = load_dict(data).workstations[0]
        self.assertFalse(guest_document(ws, load_dict(data).provisioning)['crash_dumps'])
        data['workstations'][0]['crash_dumps'] = True
        cfg = load_dict(data)
        self.assertTrue(guest_document(cfg.workstations[0], cfg.provisioning)['crash_dumps'])
        data['workstations'][0]['crash_dumps'] = 'yes'
        self.assertRaises(ConfigError, load_dict, data)


if __name__ == '__main__':
    unittest.main()

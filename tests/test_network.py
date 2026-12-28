"""Several network interfaces: Proxmox options, the plan step set_network and how apply runs it."""
import copy
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_cli import World  # noqa: E402
from test_interfaces import LAN, MGMT, with_interfaces  # noqa: E402
from workstation import cli  # noqa: E402
from workstation.apply import apply  # noqa: E402
from workstation.config import Interface, load_config, parse_config  # noqa: E402
from workstation.network import ipconfig_value, nameserver, net_value, network_changes, network_options  # noqa: E402
from workstation.plan import describe, make_plan  # noqa: E402

# What Proxmox reports for a VM that 0.1.x created from examples/config.json (it adds the MAC).
LEGACY_GAMES = {'net0': 'virtio=BC:24:11:12:34:56,bridge=vmbr0', 'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1',
                'nameserver': '10.0.0.1'}
LEGACY_OFFICE = {'net0': 'virtio=BC:24:11:12:34:57,bridge=vmbr0', 'ipconfig0': 'ip=10.0.0.81/24,gw=10.0.0.1',
                 'nameserver': '10.0.0.1'}


def two_nic_config():
    return parse_config(with_interfaces({**MGMT, 'bridge': 'vmbr0'}, {**LAN, 'bridge': 'vmbr7'}))


def env():
    for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
        os.environ[name] = 'x-' + name


class OptionsTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(net_value(Interface('a', 'vmbr0', '10.0.0.5/24')), 'virtio,bridge=vmbr0')
        self.assertEqual(net_value(Interface('a', 'vmbr0', None, dhcp=True, vlan=20, mac='BC:24:11:00:00:01')),
                         'virtio=BC:24:11:00:00:01,bridge=vmbr0,tag=20')
        self.assertEqual(net_value(Interface('a', 'vmbr0', None, dhcp=True), mac='BC:24:11:00:00:02'),
                         'virtio=BC:24:11:00:00:02,bridge=vmbr0')
        self.assertEqual(ipconfig_value(Interface('a', 'vmbr0', None, dhcp=True)), 'ip=dhcp')
        self.assertEqual(ipconfig_value(Interface('a', 'vmbr0', '10.0.0.5/24', '10.0.0.1')), 'ip=10.0.0.5/24,gw=10.0.0.1')
        self.assertEqual(ipconfig_value(Interface('a', 'vmbr0', '10.0.0.5/24')), 'ip=10.0.0.5/24')
        self.assertEqual(ipconfig_value(Interface('a', 'vmbr0', 'fd00:1::5/64', 'fd00:1::1')), 'ip6=fd00:1::5/64,gw6=fd00:1::1')

    def test_legacy_options_unchanged(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        self.assertEqual(network_options(ws), {'net0': 'virtio,bridge=vmbr0', 'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1',
                                               'nameserver': '10.0.0.1'})

    def test_two_interfaces_options(self):
        data = with_interfaces(MGMT, {**LAN, 'vlan': 20, 'dns': ['10.0.0.1', '10.0.1.1']})
        ws = parse_config(data).workstations[0]
        self.assertEqual(network_options(ws), {
            'net0': 'virtio,bridge=vmbr1', 'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1',
            'net1': 'virtio,bridge=vmbr0,tag=20', 'ipconfig1': 'ip=dhcp', 'nameserver': '10.0.0.1 10.0.1.1'})
        self.assertEqual(nameserver(ws), '10.0.0.1 10.0.1.1')

    def test_no_dns_no_nameserver(self):
        ws = parse_config(with_interfaces({k: v for k, v in MGMT.items() if k != 'dns'})).workstations[0]
        self.assertNotIn('nameserver', network_options(ws))


class ChangesTest(unittest.TestCase):
    def test_legacy_vm_matches(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        self.assertIsNone(network_changes(ws, {'tags': 'workstation', **LEGACY_GAMES}))

    def test_added_interface(self):
        ws = two_nic_config().workstations[0]
        ch = network_changes(ws, dict(LEGACY_GAMES))
        self.assertEqual(ch['options'], {'net1': 'virtio,bridge=vmbr7', 'ipconfig1': 'ip=dhcp'})
        self.assertEqual(ch['delete'], [])
        self.assertEqual(ch['slots'], [{'slot': 'net1', 'change': 'add', 'name': 'lan', 'bridge': 'vmbr7', 'vlan': None,
                                        'address': 'DHCP'}])

    def test_removed_interface_is_deleted(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        conf = {**LEGACY_GAMES, 'net1': 'virtio=BC:24:11:00:00:09,bridge=vmbr7', 'ipconfig1': 'ip=dhcp'}
        ch = network_changes(ws, conf)
        self.assertEqual(ch['options'], {})
        self.assertEqual(ch['delete'], ['net1', 'ipconfig1'])
        self.assertEqual([s['change'] for s in ch['slots']], ['remove'])

    def test_stale_ipconfig_alone_is_deleted(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        ch = network_changes(ws, {**LEGACY_GAMES, 'ipconfig3': 'ip=dhcp'})
        self.assertEqual((ch['delete'], ch['slots']), (['ipconfig3'], [{'slot': 'ipconfig3', 'change': 'remove'}]))

    def test_changed_bridge_keeps_mac(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        ws = replace(ws, interfaces=[replace(ws.interfaces[0], bridge='vmbr3', vlan=5)])
        ch = network_changes(ws, dict(LEGACY_GAMES))
        self.assertEqual(ch['options'], {'net0': 'virtio=BC:24:11:12:34:56,bridge=vmbr3,tag=5'})

    def test_configured_mac_is_compared(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        same = replace(ws, interfaces=[replace(ws.interfaces[0], mac='BC:24:11:12:34:56')])
        self.assertIsNone(network_changes(same, {**LEGACY_GAMES, 'net0': 'virtio=bc:24:11:12:34:56,bridge=vmbr0'}))
        other = replace(ws, interfaces=[replace(ws.interfaces[0], mac='BC:24:11:00:00:01')])
        self.assertEqual(network_changes(other, dict(LEGACY_GAMES))['options'],
                         {'net0': 'virtio=BC:24:11:00:00:01,bridge=vmbr0'})

    def test_address_and_nameserver_changes(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        ch = network_changes(ws, {**LEGACY_GAMES, 'ipconfig0': 'ip=10.0.0.99/24,gw=10.0.0.1', 'nameserver': '10.0.0.2'})
        self.assertEqual(ch['options'], {'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1', 'nameserver': '10.0.0.1'})
        no_dns = replace(ws, interfaces=[replace(ws.interfaces[0], dns=[])])
        self.assertEqual(network_changes(no_dns, dict(LEGACY_GAMES))['delete'], ['nameserver'])

    def test_other_nic_model_is_replaced(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        ch = network_changes(ws, {**LEGACY_GAMES, 'net0': 'e1000=BC:24:11:12:34:56,bridge=vmbr0'})
        self.assertEqual(ch['options'], {'net0': 'virtio=BC:24:11:12:34:56,bridge=vmbr0'})


def ready(config_extra):
    vms = {
        9480: {'status': 'running', 'config': {'tags': 'workstation', 'vga': 'none', 'hookscript': 'local:snippets/workstation-gpu-guard',
                                               'args': ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,'
                                                        'addr=0x1,blob=on,hostmem=4096M,venus=on'),
                                               'cores': 8, 'memory': '8192', 'ciupgrade': 0, **LEGACY_GAMES, **config_extra}},
        9481: {'status': 'running', 'config': {'tags': 'workstation', 'vga': 'virtio-gl,memory=256',
                                               'hookscript': 'local:snippets/workstation-gpu-guard',
                                               'cores': 4, 'memory': '6144', 'ciupgrade': 0, **LEGACY_OFFICE}},
    }
    return vms


class PlanApplyTest(unittest.TestCase):
    def setUp(self):
        env()

    def world(self, extra=None):
        w = World()
        w.prepared = True
        w.vms = ready(extra or {})
        return w

    def test_legacy_vm_has_no_network_step(self):
        cfg = replace(load_config(ROOT / 'examples/config.json'), host_display=None)
        plan = make_plan(cfg, self.world().pve, self.world().host)
        self.assertEqual([s.kind for s in plan.steps], ['provision', 'provision'])

    def test_adding_an_interface_is_one_step(self):
        cfg = replace(two_nic_config(), host_display=None)
        w = self.world()
        plan = make_plan(cfg, w.pve, w.host)
        self.assertEqual([(s.kind, s.target) for s in plan.steps],
                         [('set_network', 'ws-games'), ('provision', 'ws-games'), ('provision', 'ws-office')])
        step = plan.steps[0]
        self.assertEqual(step.detail, {'vmid': 9480, 'options': {'net1': 'virtio,bridge=vmbr7', 'ipconfig1': 'ip=dhcp'},
                                       'delete': [], 'slots': step.detail['slots'], 'restart': True})
        self.assertEqual(describe(step), 'add net1 lan (vmbr7, DHCP); cloud-init applies it at the next start '
                                         '(the VM is restarted, which ends every session)')
        apply(cfg, plan, w.pve, w.host, w.guest)
        kinds = [c[0] for c in w.calls]
        self.assertEqual(kinds[:3], ['shutdown', 'set_config', 'start'])
        self.assertNotIn('forget_host_key', kinds)  # the host keys stay, so the trusted one does too
        self.assertEqual(w.calls[1], ('set_config', 9480, {'net1': 'virtio,bridge=vmbr7', 'ipconfig1': 'ip=dhcp'}))
        self.assertNotIn('ws-office', [c[1] for c in w.calls if c[0] in ('set_config', 'shutdown', 'start')])
        again = make_plan(cfg, w.pve, w.host)
        self.assertEqual([s.kind for s in again.steps], ['provision', 'provision'])

    def test_removing_an_interface(self):
        cfg = replace(load_config(ROOT / 'examples/config.json'), host_display=None)
        w = self.world({'net1': 'virtio=BC:24:11:00:00:09,bridge=vmbr7', 'ipconfig1': 'ip=dhcp'})
        plan = make_plan(cfg, w.pve, w.host)
        self.assertEqual([s.kind for s in plan.steps], ['set_network', 'provision', 'provision'])
        self.assertIn('remove net1', describe(plan.steps[0]))
        apply(cfg, plan, w.pve, w.host, w.guest)
        self.assertEqual(w.calls[1], ('set_config', 9480, {'delete': 'net1,ipconfig1'}))

    def test_stopped_vm_network_change_no_restart(self):
        cfg = replace(two_nic_config(), host_display=None)
        w = self.world()
        w.vms[9480]['status'] = 'stopped'
        plan = make_plan(cfg, w.pve, w.host)
        self.assertEqual([s.kind for s in plan.steps if s.target == 'ws-games'], ['set_network', 'start_vm', 'provision'])
        self.assertFalse(plan.steps[0].detail['restart'])
        self.assertEqual(describe(plan.steps[0]), 'add net1 lan (vmbr7, DHCP); cloud-init applies it at the next start')

    def test_untagged_vm_left_alone(self):
        cfg = replace(two_nic_config(), host_display=None)
        w = self.world()
        w.vms[9480]['config']['tags'] = 'other'
        plan = make_plan(cfg, w.pve, w.host)
        self.assertNotIn('set_network', [s.kind for s in plan.steps])
        self.assertTrue(plan.problems)

    def test_new_vm_gets_all_interfaces_at_create(self):
        cfg = replace(two_nic_config(), host_display=None)
        w = World()
        w.prepared = True
        plan = make_plan(cfg, w.pve, w.host)
        self.assertNotIn('set_network', [s.kind for s in plan.steps])

    def test_status_shows_guest_addresses(self):
        from workstation.apply import status
        cfg = replace(two_nic_config(), host_display=None)
        w = self.world()
        w.guest_health['ws-games'] = {'addresses': {'eth0': ['10.0.0.80/24'], 'eth1': ['10.0.1.23/24']}}
        st = status(cfg, w.pve, None, w.guest, False)
        self.assertEqual(st['workstations']['ws-games']['addresses'], {'eth0': ['10.0.0.80/24'], 'eth1': ['10.0.1.23/24']})
        self.assertNotIn('addresses', st['workstations']['ws-office'])

    def test_plan_cli_json_shows_step(self):
        data = with_interfaces({**MGMT, 'bridge': 'vmbr0'}, {**LAN, 'bridge': 'vmbr7'})
        data['host_display'] = None
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'c.json'
            path.write_text(json.dumps(data))
            w = self.world()
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(['plan', '--config', str(path), '--format', 'json'], factories=w.factories)
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result['steps'][0]['kind'], 'set_network')
        self.assertEqual(w.calls, [])


if __name__ == '__main__':
    unittest.main()

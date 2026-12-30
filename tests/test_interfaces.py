"""Several network interfaces per workstation: configuration rules."""
import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation.config import ConfigError, parse_config  # noqa: E402

EXAMPLE = json.loads((ROOT / 'examples/config.json').read_text())
MGMT = {'name': 'mgmt', 'bridge': 'vmbr1', 'ip': '10.0.0.80/24', 'gateway': '10.0.0.1', 'dns': ['10.0.0.1']}
LAN = {'name': 'lan', 'bridge': 'vmbr0', 'dhcp': True}


def with_interfaces(*interfaces, **top):
    data = copy.deepcopy(EXAMPLE)
    ws = data['workstations'][0]
    del ws['network']
    ws['interfaces'] = [copy.deepcopy(i) for i in interfaces]
    data.update(top)
    return data


class InterfacesConfigTest(unittest.TestCase):
    def rejects(self, data, text):
        with self.assertRaises(ConfigError) as ctx:
            parse_config(data)
        self.assertIn(text, str(ctx.exception))

    def test_legacy_network_is_one_interface(self):
        ws = parse_config(copy.deepcopy(EXAMPLE)).workstations[0]
        self.assertEqual(len(ws.interfaces), 1)
        i = ws.interfaces[0]
        self.assertEqual((i.name, i.bridge, i.vlan, i.mac, i.dhcp, i.ip, i.gateway, i.dns),
                         ('main', 'vmbr0', None, None, False, '10.0.0.80/24', '10.0.0.1', ['10.0.0.1']))
        self.assertEqual(ws.address, '10.0.0.80')
        self.assertIs(ws.network, i)

    def test_two_interfaces(self):
        ws = parse_config(with_interfaces(MGMT, {**LAN, 'vlan': 20, 'mac': 'bc:24:11:00:00:01'})).workstations[0]
        self.assertEqual([i.name for i in ws.interfaces], ['mgmt', 'lan'])
        lan = ws.interfaces[1]
        self.assertEqual((lan.bridge, lan.vlan, lan.mac, lan.dhcp, lan.ip, lan.gateway), ('vmbr0', 20, 'BC:24:11:00:00:01', True, None, None))
        self.assertEqual(ws.address, '10.0.0.80')

    def test_defaults_bridge_optional_with_interfaces(self):
        data = with_interfaces(MGMT, LAN)
        for w in data['workstations'][1:]:
            w.pop('network')
            w['interfaces'] = [{**MGMT, 'ip': '10.0.0.81/24'}]
        del data['defaults']['bridge']
        cfg = parse_config(data)
        self.assertIsNone(cfg.defaults.bridge)

    def test_defaults_bridge_required_with_network(self):
        data = copy.deepcopy(EXAMPLE)
        del data['defaults']['bridge']
        self.rejects(data, 'defaults.bridge')

    def test_two_gateways_rejected(self):
        self.rejects(with_interfaces(MGMT, {'name': 'lan', 'bridge': 'vmbr0', 'ip': '10.0.1.5/24', 'gateway': '10.0.1.1'}),
                     'at most one interface may have a gateway')

    def test_bad_bridge_rejected(self):
        for bridge in ('vmbr0;reboot', 'a' * 17, '0vmbr', ''):
            with self.subTest(bridge=bridge):
                self.rejects(with_interfaces(MGMT, {**LAN, 'bridge': bridge}), 'interfaces[1].bridge')

    def test_vlan_range(self):
        for vlan in (0, 4095, True, '20'):
            with self.subTest(vlan=vlan):
                self.rejects(with_interfaces(MGMT, {**LAN, 'vlan': vlan}), 'interfaces[1].vlan')
        for vlan in (1, 4094):
            parse_config(with_interfaces(MGMT, {**LAN, 'vlan': vlan}))

    def test_dhcp_and_ip_conflict(self):
        self.rejects(with_interfaces(MGMT, {**LAN, 'ip': '10.0.1.5/24'}), 'exactly one of dhcp: true and ip')
        self.rejects(with_interfaces(MGMT, {'name': 'lan', 'bridge': 'vmbr0'}), 'exactly one of dhcp: true and ip')
        self.rejects(with_interfaces(MGMT, {**LAN, 'dhcp': False}), 'exactly one of dhcp: true and ip')

    def test_gateway_needs_static_address(self):
        self.rejects(with_interfaces(MGMT, {**LAN, 'gateway': '10.0.1.1'}),
                     'interfaces[1].gateway')

    def test_gateway_inside_network_and_family(self):
        self.rejects(with_interfaces({**MGMT, 'gateway': '10.0.5.1'}), 'interfaces[0].gateway')
        self.rejects(with_interfaces({**MGMT, 'gateway': 'fd00::1'}), 'interfaces[0].gateway')

    def test_ipv6_static(self):
        ws = parse_config(with_interfaces(MGMT, {'name': 'v6', 'bridge': 'vmbr2', 'ip': 'fd00:1::5/64'})).workstations[0]
        self.assertEqual(ws.interfaces[1].ip, 'fd00:1::5/64')

    def test_management_must_be_static(self):
        self.rejects(with_interfaces(LAN, MGMT), 'the first interface is the management interface')

    def test_source_network_reached_through_management(self):
        mgmt_no_gw = {k: v for k, v in MGMT.items() if k != 'gateway'}
        lan_gw = {'name': 'lan', 'bridge': 'vmbr0', 'ip': '10.0.1.5/24', 'gateway': '10.0.1.1'}
        data = with_interfaces(mgmt_no_gw, lan_gw)
        data['provisioning']['source_network'] = '10.0.7.0/24'
        self.rejects(data, 'provisioning.source_network')
        data['provisioning']['source_network'] = '10.0.0.0/24'
        parse_config(data)  # on the management network: fine
        data = with_interfaces(MGMT, LAN)
        data['provisioning']['source_network'] = '10.0.7.0/24'
        parse_config(data)  # management carries the gateway: fine

    def test_network_and_interfaces_exclude_each_other(self):
        data = with_interfaces(MGMT)
        data['workstations'][0]['network'] = EXAMPLE['workstations'][0]['network']
        self.rejects(data, 'set network or interfaces, not both')
        data = with_interfaces(MGMT)
        del data['workstations'][0]['interfaces']
        self.rejects(data, 'set network or interfaces')

    def test_networks_reached_through_a_card(self):
        ws = parse_config(with_interfaces(MGMT, {**LAN, 'routes': ['192.168.7.0/24', '10.60.0.0/16']})).workstations[0]
        self.assertEqual([i.routes for i in ws.interfaces], [[], ['192.168.7.0/24', '10.60.0.0/16']])

    def test_routes_that_cannot_work_are_rejected(self):
        static = {'name': 'lan', 'bridge': 'vmbr0', 'ip': '10.0.1.5/24'}
        for lan, text in (({**LAN, 'routes': ['0.0.0.0/0']}, 'the default route'),
                          ({**LAN, 'routes': ['10.60.0.1/16']}, 'interfaces[1].routes'),
                          ({**LAN, 'routes': ['fd00:1::/64']}, 'IPv4'),
                          ({**LAN, 'routes': ['10.0.0.0/24']}, 'attached'),
                          ({**LAN, 'routes': ['10.0.0.128/25']}, 'attached'),
                          ({**static, 'routes': ['10.60.0.0/16']}, 'needs a gateway')):
            with self.subTest(lan=lan):
                self.rejects(with_interfaces(MGMT, lan), text)
        self.rejects(with_interfaces({**MGMT, 'routes': ['10.60.0.0/16']}), 'more than one interface')
        self.rejects(with_interfaces({**MGMT, 'routes': ['10.60.0.0/16']}, {**LAN, 'routes': ['10.60.0.0/16']}),
                     'only one interface')

    def test_duplicates_and_overlaps(self):
        self.rejects(with_interfaces(MGMT, {**LAN, 'name': 'mgmt'}), 'names must be unique')
        self.rejects(with_interfaces(MGMT, {**LAN, 'bridge': 'vmbr1'}), 'same bridge and VLAN')
        parse_config(with_interfaces(MGMT, {**LAN, 'bridge': 'vmbr1', 'vlan': 30}))
        self.rejects(with_interfaces(MGMT, {'name': 'b', 'bridge': 'vmbr0', 'ip': '10.0.0.200/25'}), 'overlap')

    def test_mac(self):
        for mac in ('01:00:5e:00:00:01', '00:00:00:00:00:00', 'bc:24:11:00:00', 'zz:24:11:00:00:01'):
            with self.subTest(mac=mac):
                self.rejects(with_interfaces(MGMT, {**LAN, 'mac': mac}), 'interfaces[1].mac')
        data = with_interfaces({**MGMT, 'mac': 'BC:24:11:00:00:01'})
        data['workstations'][1].pop('network')
        data['workstations'][1]['interfaces'] = [{**MGMT, 'ip': '10.0.0.81/24', 'mac': 'bc:24:11:00:00:01'}]
        self.rejects(data, 'MAC addresses must be unique')

    def test_dns_joined_at_most_three(self):
        self.rejects(with_interfaces({**MGMT, 'dns': ['10.0.0.1', '10.0.0.2']}, {**LAN, 'dns': ['10.0.1.1', '10.0.1.2']}),
                     'at most 3 DNS servers')
        parse_config(with_interfaces({**MGMT, 'dns': ['10.0.0.1', '10.0.0.2']}, {**LAN, 'dns': ['10.0.0.2', '10.0.1.1']}))

    def test_interface_limits_and_names(self):
        self.rejects(with_interfaces(), 'interfaces')
        many = [MGMT] + [{'name': f'n{i}', 'bridge': f'vmbr{i}', 'dhcp': True} for i in range(1, 9)]
        self.rejects(with_interfaces(*many), 'interfaces')
        self.rejects(with_interfaces({**MGMT, 'name': 'Mgmt'}), 'interfaces[0].name')
        self.rejects(with_interfaces({**MGMT, 'zone': 'x'}), 'unknown key zone')


if __name__ == '__main__':
    unittest.main()

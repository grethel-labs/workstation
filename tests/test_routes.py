"""With several network cards a request is answered through the card it came in on."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest'))

import routes  # noqa: E402

ADDRS = [{'ifname': 'lo', 'ifindex': 1, 'addr_info': [{'local': '127.0.0.1', 'scope': 'host'}]},
         {'ifname': 'eth0', 'ifindex': 2, 'addr_info': [{'local': '10.0.0.5', 'scope': 'global'}]},
         {'ifname': 'eth1', 'ifindex': 3, 'addr_info': [{'local': '192.168.1.7', 'scope': 'global'},
                                                        {'local': '169.254.3.3', 'scope': 'link'}]},
         {'ifname': 'podman0', 'ifindex': 4, 'addr_info': [{'local': '10.88.0.1', 'scope': 'global'}]}]
TWO = [{'dst': 'default', 'gateway': '10.0.0.1', 'dev': 'eth0'},
       {'dst': 'default', 'gateway': '192.168.1.1', 'dev': 'eth1', 'metric': 200}]


class Plan(unittest.TestCase):
    def test_one_card_with_a_gateway_changes_nothing(self):
        self.assertEqual(routes.plan('-4', ADDRS, TWO[:1]), [])
        self.assertEqual(routes.plan('-4', ADDRS, []), [])

    def test_what_comes_from_a_cards_address_goes_through_that_cards_gateway(self):
        cmds = [' '.join(c) for c in routes.plan('-4', ADDRS, TWO)]
        self.assertIn('ip -4 route replace default via 192.168.1.1 dev eth1 onlink table 203', cmds)
        self.assertIn('ip -4 rule add from 192.168.1.7 lookup 203 priority 20001', cmds)
        self.assertIn('ip -4 route replace default via 10.0.0.1 dev eth0 onlink table 202', cmds)
        self.assertIn('ip -4 rule add from 10.0.0.5 lookup 202 priority 20001', cmds)

    def test_specific_routes_still_come_first(self):
        # directly attached networks and routes set by hand or by a VPN keep working from every address
        cmds = [' '.join(c) for c in routes.plan('-4', ADDRS, TWO)]
        self.assertIn('ip -4 rule add from 192.168.1.7 lookup main suppress_prefixlength 0 priority 20000', cmds)

    def test_link_addresses_and_cards_without_a_gateway_are_left_alone(self):
        text = str(routes.plan('-4', ADDRS, TWO))
        for other in ('169.254.3.3', '127.0.0.1', '10.88.0.1'):
            self.assertNotIn(other, text)

    def test_the_lower_metric_wins_among_two_gateways_of_one_card(self):
        more = TWO + [{'dst': 'default', 'gateway': '192.168.1.254', 'dev': 'eth1', 'metric': 900}]
        self.assertNotIn('192.168.1.254', str(routes.plan('-4', ADDRS, more)))


class Networks(unittest.TestCase):
    """Networks the configuration names for a card (interfaces[].routes)."""

    WANTED = {'eth1': ['10.60.0.0/16', '192.168.4.7/32', 'fd00:1::/64']}

    def kernel(self, there, defaults=TWO):
        asked = []

        def run(argv):
            asked.append(' '.join(argv))
            if argv[1] == '-j':
                if 'proto' in argv:
                    return json.dumps(there if argv[2] == '-4' else [])
                if argv[2] == '-6' or argv[3] == 'rule':
                    return '[]'
                return json.dumps(ADDRS if argv[3] == 'addr' else defaults if 'main' in argv else [])
            return None if argv[2:4] == ['rule', 'del'] else ''
        return run, asked

    def test_they_go_through_that_cards_gateway(self):
        run, asked = self.kernel([])
        routes.apply(run, networks=self.WANTED)
        self.assertIn('ip -4 route replace 10.60.0.0/16 via 192.168.1.1 dev eth1 onlink proto 201', asked)
        self.assertIn('ip -4 route replace 192.168.4.7/32 via 192.168.1.1 dev eth1 onlink proto 201', asked)
        self.assertFalse([a for a in asked if 'fd00:1::' in a])  # the card has no IPv6 gateway

    def test_nothing_is_touched_when_they_are_there(self):
        there = [{'dst': '10.60.0.0/16', 'gateway': '192.168.1.1', 'dev': 'eth1'},
                 {'dst': '192.168.4.7', 'gateway': '192.168.1.1', 'dev': 'eth1'}]
        run, asked = self.kernel(there)
        routes.apply(run, networks=self.WANTED)
        self.assertFalse([a for a in asked if 'proto 201' in a and '-j' not in a])

    def test_a_network_no_longer_named_and_an_old_gateway_go(self):
        there = [{'dst': '10.70.0.0/16', 'gateway': '192.168.1.1', 'dev': 'eth1'},
                 {'dst': '10.60.0.0/16', 'gateway': '192.168.1.254', 'dev': 'eth1'}]
        run, asked = self.kernel(there)
        routes.apply(run, networks=self.WANTED)
        self.assertIn('ip -4 route del 10.70.0.0/16 via 192.168.1.1 dev eth1 proto 201', asked)
        self.assertFalse([a for a in asked if 'route del 10.60' in a])  # replace swaps it
        self.assertIn('ip -4 route replace 10.60.0.0/16 via 192.168.1.1 dev eth1 onlink proto 201', asked)

    def test_a_card_without_its_gateway_yet_gets_none(self):
        # DHCP has not answered: the hook runs again when it has
        run, asked = self.kernel([], defaults=TWO[:1])
        routes.apply(run, networks=self.WANTED)
        self.assertFalse([a for a in asked if 'route replace 10.60' in a])

    def test_clear_takes_them_away(self):
        run, asked = self.kernel([{'dst': '10.60.0.0/16', 'gateway': '192.168.1.1', 'dev': 'eth1'}])
        routes.apply(run, clear=True, networks=self.WANTED)
        self.assertIn('ip -4 route del 10.60.0.0/16 via 192.168.1.1 dev eth1 proto 201', asked)
        self.assertFalse([a for a in asked if 'replace' in a])


class Apply(unittest.TestCase):
    def test_old_rules_go_first_and_only_ours(self):
        left = {'20000': 2, '20001': 1}
        asked = []

        def run(argv):
            asked.append(argv)
            if argv[1:2] == ['-j']:
                return '[]'
            if argv[2:4] == ['rule', 'del']:
                left[argv[-1]] -= 1
                return '' if left[argv[-1]] >= 0 else None  # None: nothing left to delete
            return ''
        routes.apply(run, clear=True)
        deleted = [a for a in asked if a[2:4] == ['rule', 'del']]
        self.assertEqual({a[-1] for a in deleted}, {'20000', '20001'})
        self.assertEqual({a[1] for a in deleted}, {'-4', '-6'})

    def kernel(self, rules, routes_in_tables):
        """run() of a guest with two cards; rules and routes as `ip -j` shows them."""
        asked = []

        def run(argv):
            asked.append(argv)
            if argv[1] == '-j':
                if argv[2] == '-6':
                    return '[]'
                if argv[3] == 'addr':
                    return json.dumps(ADDRS)
                if argv[3] == 'rule':
                    return json.dumps(rules)
                return json.dumps(TWO if 'main' in argv else routes_in_tables)
            return None if argv[2:4] == ['rule', 'del'] else ''
        return run, asked

    RULES = [{'priority': 0, 'src': 'all', 'table': 'local'},
             *[{'priority': 20000, 'src': a, 'table': 'main', 'suppress_prefixlen': 0}
               for a in ('10.0.0.5', '192.168.1.7')],
             {'priority': 20001, 'src': '10.0.0.5', 'table': '202'},
             {'priority': 20001, 'src': '192.168.1.7', 'table': '203'},
             {'priority': 32766, 'src': 'all', 'table': 'main'}]
    TABLES = [{'dst': 'default', 'gateway': '10.0.0.1', 'dev': 'eth0', 'table': '202'},
              {'dst': 'default', 'gateway': '192.168.1.1', 'dev': 'eth1', 'table': '203'}, *TWO]

    def test_nothing_is_touched_when_everything_is_already_so(self):
        # the hook also runs on a lease renewal: a running stream must not see a gap
        run, asked = self.kernel(self.RULES, self.TABLES)
        routes.apply(run)
        self.assertEqual([a for a in asked if a[1] != '-j'], [])

    def test_a_changed_address_or_gateway_sets_them_anew(self):
        stale = [dict(r, src='192.168.1.9') if r.get('src') == '192.168.1.7' else r for r in self.RULES]
        moved = [dict(r, gateway='192.168.1.254') if r.get('table') == '203' else r for r in self.TABLES]
        for rules, tables in ((stale, self.TABLES), (self.RULES, moved), (self.RULES[:1], [])):
            run, asked = self.kernel(rules, tables)
            routes.apply(run)
            self.assertIn(['ip', '-4', 'rule', 'add', 'from', '192.168.1.7', 'lookup', '203', 'priority', '20001'], asked)

    def test_rules_left_from_a_second_card_that_is_gone_are_removed(self):
        run, asked = self.kernel(self.RULES, [])

        def one_card(argv):
            return json.dumps(TWO[:1]) if argv[1] == '-j' and 'main' in argv else run(argv)
        routes.apply(one_card)
        self.assertIn(['ip', '-4', 'rule', 'del', 'priority', '20001'], asked)


NAMESPACE = r"""
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
import routes
def ip(*a): return subprocess.run(['ip', *a], check=True, capture_output=True, text=True).stdout
def way(to, *src): return json.loads(ip('-j', 'route', 'get', to, *src))[0]
ip('link', 'set', 'lo', 'up')
for dev, own in (('eth0', '10.0.0.5/24'), ('eth1', '192.168.1.7/24')):
    ip('link', 'add', dev, 'type', 'dummy'); ip('addr', 'add', own, 'dev', dev); ip('link', 'set', dev, 'up')
ip('route', 'add', 'default', 'via', '10.0.0.1', 'dev', 'eth0')
ip('route', 'add', 'default', 'via', '192.168.1.1', 'dev', 'eth1', 'metric', '200')
ip('route', 'add', '10.80.0.0/16', 'via', '192.168.1.1', 'dev', 'eth1')      # one somebody set by hand
seen = {'before': way('10.60.0.10')['dev']}
routes.apply(routes._run, networks={'eth1': ['10.60.0.0/16', '10.80.0.0/16']})
new = way('10.60.0.10')
seen['after'] = [new['dev'], new['gateway'], new['prefsrc']]
seen['by hand'] = way('10.80.1.1')['dev']
seen['elsewhere'] = way('8.8.8.8')['dev']
kept = ip('route', 'show', 'table', 'all')
routes.apply(routes._run, networks={'eth1': ['10.60.0.0/16', '10.80.0.0/16']})
seen['again'] = ip('route', 'show', 'table', 'all') == kept
ip('route', 'del', 'default', 'via', '192.168.1.1', 'dev', 'eth1', 'metric', '200')
ip('route', 'add', 'default', 'via', '192.168.1.254', 'dev', 'eth1', 'metric', '200')
routes.apply(routes._run, networks={'eth1': ['10.60.0.0/16']})
seen['new gateway'] = way('10.60.0.10')['gateway']
seen['no longer named'] = way('10.80.1.1')['dev']
routes.apply(routes._run, clear=True)
seen['cleared'] = way('10.60.0.10')['dev']
print(json.dumps(seen))
"""


def namespaces() -> bool:
    try:
        return subprocess.run(['unshare', '-rn', 'ip', 'link', 'add', 'x', 'type', 'dummy'], capture_output=True,
                              timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(namespaces(), 'needs unprivileged network namespaces')
class Kernel(unittest.TestCase):
    def test_a_real_kernel_sends_the_networks_through_the_card(self):
        done = subprocess.run(['unshare', '-rn', sys.executable, '-c', NAMESPACE, str(ROOT / 'guest')],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            'before': 'eth0', 'after': ['eth1', '192.168.1.1', '192.168.1.7'], 'by hand': 'eth1',
            'elsewhere': 'eth0', 'again': True, 'new gateway': '192.168.1.254', 'no longer named': 'eth0',
            'cleared': 'eth0'})
        self.assertEqual(done.stderr, '')


if __name__ == '__main__':
    unittest.main()

"""With several network cards a request is answered through the card it came in on."""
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
        routes.apply(run)
        deleted = [a for a in asked if a[2:4] == ['rule', 'del']]
        self.assertEqual({a[-1] for a in deleted}, {'20000', '20001'})
        self.assertEqual({a[1] for a in deleted}, {'-4', '-6'})


if __name__ == '__main__':
    unittest.main()

"""With several network cards a request is answered through the card it came in on."""
import json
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


if __name__ == '__main__':
    unittest.main()

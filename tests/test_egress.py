"""The targets the desktop users of a workstation may not reach: what goes to the guest and what health says."""
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation import apply as ops  # noqa: E402
from workstation.guest import guest_document  # noqa: E402


def limited(users_full=(0,)):
    d = copy.deepcopy(EXAMPLE)
    w = d['workstations'][0]
    w['egress'] = {'blocked': [{'to': '10.0.0.1', 'ports': [8006]}]}
    for i in users_full:
        w['users'][i]['full_egress'] = True
    return load_dict(d)


class Document(unittest.TestCase):
    def document(self, cfg):
        with mock.patch('workstation.config.SecretRef.resolve', return_value='x'):
            return guest_document(cfg.workstations[0], cfg.provisioning)

    def test_the_guest_gets_the_list_and_who_it_limits(self):
        cfg = limited()
        self.assertEqual(self.document(cfg)['egress'], {'blocked': [{'to': '10.0.0.1/32', 'ports': [8006]}],
                                                        'users': [u.name for u in cfg.workstations[0].users[1:]]})
        self.assertEqual(self.document(load_dict(EXAMPLE))['egress'], {})


class Health(unittest.TestCase):
    def problems(self, cfg, egress):
        entry = {'vm': 'running', 'renderer': 'virgl', 'vulkan': 'Venus', **({'egress': egress} if egress else {})}
        st = {'workstations': {w.name: entry for w in cfg.workstations}, 'kiosk': None}
        return [p for p in ops.health_problems(cfg, st) if 'egress' in p]

    def test_a_block_that_is_in_place_is_no_problem(self):
        self.assertEqual(self.problems(limited(), {'ok': True, 'can_lift': []}), [])

    def test_a_missing_or_changed_block_is_said(self):
        for egress in (None, {'ok': False, 'can_lift': []}):
            self.assertIn('missing or was changed', self.problems(limited(), egress)[0])

    def test_an_administrator_among_the_limited_is_named(self):
        self.assertIn('ben', self.problems(limited(), {'ok': True, 'can_lift': ['ben']})[0])

    def test_nothing_is_said_without_a_list(self):
        self.assertEqual(self.problems(load_dict(EXAMPLE), None), [])

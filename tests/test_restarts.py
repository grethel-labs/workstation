"""Services that an upgrade left running old code: which may be restarted when, and what is said about it."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'guest'))

import restarts  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation import apply as ops  # noqa: E402
from workstation.config import ConfigError  # noqa: E402
from workstation.guest import guest_document  # noqa: E402

GATE, AVAHI, LIGHTDM = 'workstation-gate.service', 'avahi-daemon.service', 'lightdm.service'
ANNA, BEN = 'workstation-kasm@anna.service', 'workstation-kasm@ben.service'
NOBODY = {'moonlight': False, 'browser': []}
NIGHT = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
DAY = NIGHT.replace(hour=15)


def pending(*units, since=NIGHT, security=False):
    return {u: {'since': since.isoformat(), 'security': security} for u in units}


def cfg(**workstation):
    d = copy.deepcopy(EXAMPLE)
    d['workstations'][0].update(workstation)
    return load_dict(d)


class Configured(unittest.TestCase):
    def test_forcing_after_days_is_a_setting_that_is_off(self):
        self.assertEqual(cfg().workstations[0].restart_force_days, 0)
        self.assertEqual(cfg(restart_force_days=7).workstations[0].restart_force_days, 7)
        for bad in (-1, 366, '7', True):
            with self.assertRaises(ConfigError):
                cfg(restart_force_days=bad)
        with mock.patch('workstation.config.SecretRef.resolve', return_value='x'):
            c = cfg(restart_force_days=7)
            self.assertEqual(guest_document(c.workstations[0], c.provisioning)['restart_force_days'], 7)


class Health(unittest.TestCase):
    def problems(self, restarts_report, now=NIGHT + timedelta(days=2)):
        c = cfg()
        entry = {'vm': 'running', 'renderer': 'virgl', 'vulkan': 'Venus', 'restarts': restarts_report}
        st = {'workstations': {w.name: entry for w in c.workstations}, 'kiosk': None}
        with mock.patch.object(ops, '_utc', return_value=now):
            return [p for p in ops.health_problems(c, st) if 'restart' in p or 'reboot' in p]

    def waiting(self, security=False):
        return {'services': [{'unit': ANNA, 'since': NIGHT.isoformat(), 'security': security}]}

    def test_a_security_update_that_waits_is_said_at_once_and_clearly(self):
        said = self.problems(self.waiting(security=True), now=NIGHT + timedelta(minutes=1))
        self.assertIn('security update', said[0])
        self.assertIn(ANNA, said[0])

    def test_another_update_is_said_when_it_has_waited_a_day(self):
        self.assertEqual(self.problems(self.waiting(), now=NIGHT + timedelta(hours=23)), [])
        self.assertIn('waits for a restart', self.problems(self.waiting())[0])

    def test_a_new_kernel_is_only_said(self):
        self.assertIn('reboot', self.problems({'reboot': True})[0])


class Listing(unittest.TestCase):
    def test_only_the_workstations_own_services_are_looked_after(self):
        text = ('NEEDRESTART-VER: 3.11\nNEEDRESTART-SVC: dbus.service\nNEEDRESTART-SVC: workstation-gate.service\n'
                'NEEDRESTART-SVC: workstation-kasm@anna.service\nNEEDRESTART-SVC: lightdm.service\n'
                'NEEDRESTART-SVC: avahi-daemon.service\nNEEDRESTART-SVC: workstation-kasm@../x.service\n')
        self.assertEqual(restarts.listed(text), [GATE, ANNA, LIGHTDM, AVAHI])

    def test_the_time_it_began_to_wait_is_kept_and_what_is_done_is_forgotten(self):
        state = restarts.note(pending(GATE, ANNA), [ANNA, BEN], DAY, security=True)
        self.assertEqual(state, {ANNA: {'since': NIGHT.isoformat(), 'security': True},
                                 BEN: {'since': DAY.isoformat(), 'security': True}})


class Choose(unittest.TestCase):
    def choose(self, state, now=NIGHT, busy=NOBODY, unused=lambda unit: True, force_days=0):
        return restarts.choose(state, now=now, busy=busy, unused=unused, force_days=force_days)

    def test_nothing_is_restarted_by_day(self):
        self.assertEqual(self.choose(pending(GATE, ANNA, LIGHTDM), now=DAY), [])

    def test_what_costs_no_work_goes_at_night_when_nobody_is_connected(self):
        state = pending(GATE, AVAHI)
        self.assertEqual(self.choose(state, unused=lambda unit: False), [GATE, AVAHI])
        self.assertEqual(self.choose(state, busy={'moonlight': True, 'browser': []}), [])
        self.assertEqual(self.choose(state, busy={'moonlight': False, 'browser': ['ben']}), [])

    def test_a_desktop_waits_until_nothing_is_open_in_it(self):
        state = pending(ANNA, BEN, LIGHTDM)
        self.assertEqual(self.choose(state, unused=lambda unit: unit == BEN), [BEN])
        self.assertEqual(self.choose(state, busy={'moonlight': False, 'browser': ['ben']}), [ANNA, LIGHTDM])
        self.assertEqual(self.choose(state, busy={'moonlight': True, 'browser': []}), [ANNA, BEN])

    def test_forcing_after_days_is_off_unless_set(self):
        old = pending(ANNA, since=NIGHT - timedelta(days=30))
        self.assertEqual(self.choose(old, unused=lambda unit: False), [])
        self.assertEqual(self.choose(old, unused=lambda unit: False, force_days=7), [ANNA])
        self.assertEqual(self.choose(old, unused=lambda unit: False, force_days=31), [])
        self.assertEqual(self.choose(old, now=DAY, unused=lambda unit: False, force_days=7), [])


class Console(unittest.TestCase):
    """The console is unused only when it is certain who sits there and what they have open."""
    SESSIONS = {'8': 'Name=anna\nSeat=seat0\nClass=user\nState=active\n',
                '9': 'Name=ben\nSeat=\nClass=user\nState=active\n',
                'c1': 'Name=lightdm\nSeat=seat0\nClass=greeter\nState=online\n',
                '7': 'Name=carl\nSeat=seat0\nClass=user\nState=closing\n'}

    def loginctl(self, broken=None):
        def run(argv):
            if argv[1] == broken:
                return None
            if argv[1] == 'list-sessions':
                return ''.join(f'{i} 1000 x\n' for i in self.SESSIONS)
            return self.SESSIONS[argv[2]]
        return run

    def test_the_people_logged_in_at_the_screen(self):
        self.assertEqual(restarts.seat_people(self.loginctl()), ['anna'])

    def test_who_is_there_stays_unknown_when_loginctl_fails(self):
        for command in ('list-sessions', 'show-session'):
            self.assertIsNone(restarts.seat_people(self.loginctl(broken=command)))

    def test_only_the_sign_in_screen_is_a_console_nobody_uses(self):
        self.assertEqual(restarts.console_sessions([], lambda name: [], {}), ([], True))

    def test_a_person_whose_desktop_cannot_be_looked_at_is_not_nobody(self):
        browser_only = [{'DISPLAY': ':10.0'}]
        for envs in ([], browser_only):  # another desktop than Xfce, or only their browser desktop found
            self.assertFalse(restarts.console_sessions(['anna'], lambda name: envs, {'anna': ':10'})[1])
        self.assertFalse(restarts.console_sessions(None, lambda name: [], {})[1])

    def test_the_console_desktop_of_the_person_there_is_looked_at(self):
        envs = [{'DISPLAY': ':10.0'}, {'DISPLAY': ':0.0'}]
        self.assertEqual(restarts.console_sessions(['anna'], lambda name: envs, {'anna': ':10'}),
                         ([('anna', {'DISPLAY': ':0.0'})], True))


class Busy(unittest.TestCase):
    def test_nothing_is_restarted_when_it_cannot_be_told_who_is_connected(self):
        def fails():
            raise RuntimeError('ss failed')
        for ask in (fails, lambda: {'moonlight': False}, lambda: {}):
            busy = restarts.connected(ask)
            self.assertIsNone(busy)
            old = {restarts.GATE: {'since': '2026-01-01T00:00:00+00:00', 'security': True}}
            night = datetime(2026, 12, 28, 3, tzinfo=timezone.utc)
            self.assertEqual(restarts.choose(old, now=night, busy=busy, unused=lambda u: True, force_days=1), [])

    def test_asked_strictly_a_failing_look_is_an_error_not_nobody(self):
        import provision
        with mock.patch.object(provision, 'kasm_sessions', return_value={'anna': {'port': 8443}}), \
                mock.patch.object(provision, 'sunshine_busy', return_value=False), \
                mock.patch.object(provision, 'DRYRUN', False), \
                mock.patch.object(provision.subprocess, 'run',
                                  return_value=mock.Mock(returncode=1, stdout='', stderr='no')):
            self.assertRaises(RuntimeError, provision.busy, strict=True)
        with mock.patch.object(provision, 'DRYRUN', False), \
                mock.patch.object(provision.urllib.request, 'urlopen', side_effect=OSError('timeout')), \
                mock.patch.object(provision, 'run', return_value='4711\n'):
            self.assertRaises(RuntimeError, provision.sunshine_busy, strict=True)
            self.assertFalse(provision.sunshine_busy())
        with mock.patch.object(provision, 'DRYRUN', False), \
                mock.patch.object(provision.urllib.request, 'urlopen', side_effect=OSError('refused')), \
                mock.patch.object(provision, 'run', return_value=''):
            self.assertFalse(provision.sunshine_busy(strict=True))  # Sunshine is not running: nobody streams


class Unused(unittest.TestCase):
    def xprop(self, *types, fail=False):
        def run(argv):
            if fail:
                return None
            if '-root' in argv:
                return '_NET_CLIENT_LIST(WINDOW): window id # ' + ', '.join(f'0x{i + 1}' for i in range(len(types)))
            return f'_NET_WM_WINDOW_TYPE(ATOM) = {types[int(argv[argv.index("-id") + 1], 16) - 1]}'
        return run

    def test_only_the_desktop_and_its_panel_is_nothing_open(self):
        self.assertTrue(restarts.nothing_open(self.xprop('_NET_WM_WINDOW_TYPE_DESKTOP', '_NET_WM_WINDOW_TYPE_DOCK')))

    def test_a_notice_on_the_screen_is_not_something_open(self):
        # the hint "Restart pending" stays on screen when critical: it must not hold the restart up
        self.assertTrue(restarts.nothing_open(self.xprop('_NET_WM_WINDOW_TYPE_DOCK',
                                                         '_NET_WM_WINDOW_TYPE_NOTIFICATION')))

    def test_a_window_of_a_program_or_no_answer_counts_as_used(self):
        self.assertFalse(restarts.nothing_open(self.xprop('_NET_WM_WINDOW_TYPE_DOCK', '_NET_WM_WINDOW_TYPE_NORMAL')))
        self.assertFalse(restarts.nothing_open(self.xprop(fail=True)))


class Security(unittest.TestCase):
    HISTORY = ('Start-Date: 2026-12-27  06:00:00\nUpgrade: old:amd64 (1, 2)\nEnd-Date: 2026-12-27  06:00:05\n\n'
               'Start-Date: 2026-12-28  06:00:00\nUpgrade: libssl3t64:amd64 (3.0-1, 3.0-2), tzdata:all (1, 2)\n')
    POLICY = ('libssl3t64:\n  Installed: 3.0-2\n  Candidate: 3.0-2\n  Version table:\n *** 3.0-2 500\n'
              '        500 http://security.ubuntu.com/ubuntu resolute-security/main amd64 Packages\n'
              '        100 /var/lib/dpkg/status\n     3.0-1 500\n        500 http://a resolute/main amd64 Packages\n')

    def test_an_upgrade_from_the_security_suite_is_said_to_be_one(self):
        since = datetime(2026, 12, 28, 0, 0)
        asked = []

        def policy(names):
            asked.extend(names)
            return self.POLICY
        self.assertTrue(restarts.security_upgrade(self.HISTORY, since, policy))
        self.assertEqual(asked, ['libssl3t64', 'tzdata'])
        self.assertFalse(restarts.security_upgrade(self.HISTORY, since, lambda names: self.POLICY.replace('-security', '-updates')))
        self.assertFalse(restarts.security_upgrade(self.HISTORY, datetime(2026, 12, 29), policy))


class Said(unittest.TestCase):
    def test_the_report_names_what_waits_and_a_new_kernel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, reboot = Path(tmp) / 'restarts.json', Path(tmp) / 'reboot-required'
            self.assertEqual(restarts.report(state, reboot), {})
            state.write_text(json.dumps(pending(ANNA, security=True)))
            reboot.write_text('')
            self.assertEqual(restarts.report(state, reboot), {
                'services': [{'unit': ANNA, 'since': NIGHT.isoformat(), 'security': True}], 'reboot': True})


if __name__ == '__main__':
    unittest.main()

"""Before apply: which running sessions a setup would end (provision.py preview, and `plan`)."""
import importlib.util
import json
import tempfile
import unittest
from unittest import mock

import test_guest
from test_cli import ROOT, World, run_cli
from test_guest import document

SCREEN = 'lightdm.service'


class Preview(unittest.TestCase):
    """In the dry-run guest: set up, then ask what another setup would end."""
    setUp = test_guest.ProvisionDryRun.setUp
    tearDown = test_guest.ProvisionDryRun.tearDown
    run_provision = test_guest.ProvisionDryRun.run_provision
    commands = test_guest.ProvisionDryRun.commands
    snapshot = test_guest.ProvisionDryRun.snapshot
    tv_document = test_guest.ProvisionDryRun.tv_document
    multi = test_guest.ProvisionDryRun.multi_console_document

    def set_up(self, doc):
        self.run_provision(doc)
        tls = self.root / 'etc/workstation/tls'  # the dry run makes no certificate; a set up workstation has one
        tls.mkdir(parents=True, exist_ok=True)
        for name in ('cert.pem', 'local.pem'):
            (tls / name).touch()

    def preview(self, doc):
        self.log.write_text('')
        before = self.snapshot()
        out = self.run_provision(doc, 'preview')
        self.assertEqual(self.snapshot(), before)  # nothing was written
        for command in self.commands():
            self.assertNotIn(command['argv'][:2], [['systemctl', 'restart'], ['systemctl', 'disable'],
                                                   ['systemctl', 'enable'], ['apt-get', 'install']])
        return out

    def test_the_same_setup_again_ends_nothing(self):
        for doc in (document(), self.multi(), self.tv_document()):
            with self.subTest(users=[u['name'] for u in doc['users']]):
                self.set_up(doc)
                self.assertEqual(self.preview(doc), {'ends': []})
                self.tearDown()
                self.setUp()  # a fresh guest: the dry run keeps the desktops of people who left

    def test_another_screen_resolution_ends_the_session_at_the_screen(self):
        self.set_up(document())
        self.assertEqual(self.preview(document(console_resolution='2560x1440')), {'ends': [SCREEN]})

    def test_a_sign_in_gate_ends_the_browser_desktops(self):
        self.set_up(document())
        gated = document()
        gated['browser']['sign_in'] = {'check': 'https://ws.example.org/outpost.goauthentik.io/auth/caddy',
                                       'user_header': 'X-authentik-username'}
        ends = self.preview(gated)['ends']
        self.assertIn('workstation-kasm@ben.service', ends)
        self.assertIn('workstation-kasm@carl.service', ends)

    def test_a_person_without_browser_desktop_from_now_on(self):
        self.set_up(document())
        users = [dict(u, browser=False) if u['name'] == 'carl' else u for u in document()['users']]
        self.assertIn('workstation-kasm@carl.service', self.preview(document(users=users))['ends'])

    def test_a_volume_that_is_not_mounted_yet_cannot_be_predicted(self):
        self.set_up(document())
        out = self.preview(document(volumes=['home']))
        self.assertIn('home volume', out['unpredictable'])


class Ports(unittest.TestCase):
    """A session must not start while another program still holds its port."""
    setUp = test_guest.ProvisionDryRun.setUp
    tearDown = test_guest.ProvisionDryRun.tearDown
    run_provision = test_guest.ProvisionDryRun.run_provision
    commands = test_guest.ProvisionDryRun.commands

    def gated(self, **extra):
        doc = document(**extra)
        doc['browser']['sign_in'] = {'check': 'https://ws.example.org/outpost.goauthentik.io/auth/caddy',
                                     'user_header': 'X-authentik-username'}
        return doc

    def order(self, before, after):
        self.run_provision(before)
        self.log.write_text('')
        self.run_provision(after)
        return [' '.join(c['argv']) for c in self.commands()]

    def assert_before(self, ran, first, later):
        self.assertIn(first, ran)
        self.assertLess(ran.index(first), ran.index(later))

    def test_sign_in_turned_on_frees_every_port_first(self):
        ran = self.order(document(), self.gated())
        for name in ('ben', 'carl'):
            self.assert_before(ran, f'systemctl stop workstation-kasm@{name}.service',
                               'systemctl restart workstation-kasm@ben.service')

    def test_sign_in_turned_off_stops_the_gate_first(self):
        ran = self.order(self.gated(), document())
        self.assert_before(ran, 'systemctl stop workstation-gate.service',
                           'systemctl restart workstation-kasm@ben.service')

    def test_a_person_who_left_frees_the_port_before_the_next_moves_up(self):
        users = [dict(u, browser=False) if u['name'] == 'ben' else u for u in document()['users']]
        ran = self.order(document(), document(users=users))
        self.assert_before(ran, 'systemctl disable --now workstation-kasm@ben.service',
                           'systemctl restart workstation-kasm@carl.service')

    def test_the_same_setup_again_stops_nothing(self):
        for doc in (document(), self.gated()):
            ran = self.order(doc, doc)
            self.assertFalse([c for c in ran if c.startswith(('systemctl stop workstation-', 'systemctl disable --now workstation-kasm'))])


class Network(unittest.TestCase):
    """Two network cards: a changed rule restarts the guest's network, which drops connections briefly."""
    setUp = test_guest.ProvisionDryRun.setUp
    tearDown = test_guest.ProvisionDryRun.tearDown
    run_provision = test_guest.ProvisionDryRun.run_provision
    commands = test_guest.ProvisionDryRun.commands

    def test_the_preview_says_when_the_guest_network_restarts(self):
        one, two = document(), document(reverse_path_filter=True)
        self.run_provision(one)
        for name in ('cert.pem', 'local.pem'):
            (self.root / 'etc/workstation/tls').mkdir(parents=True, exist_ok=True)
            (self.root / 'etc/workstation/tls' / name).touch()
        self.assertIn('systemd-networkd.service', self.run_provision(two, 'preview')['ends'])
        self.run_provision(two)
        self.assertNotIn('systemd-networkd.service', self.run_provision(two, 'preview')['ends'])
        self.assertIn('systemd-networkd.service', self.run_provision(one, 'preview')['ends'])


class ReadOnly(unittest.TestCase):
    def test_the_guest_runs_the_preview_on_a_read_only_system(self):
        """A write the preview forgot to guard fails there, and the answer is "cannot be predicted"."""
        from workstation import guest
        ran = []

        class Runner:
            def run(self, argv, stdin=None, timeout=None):
                ran.append(argv)
                return '{"ends": []}'

        g = guest.Guest.__new__(guest.Guest)
        g.runner = Runner()
        g._upload = lambda: None
        with mock.patch.object(guest, 'guest_document', lambda *a: {}):
            self.assertEqual(g.preview(None, None), {'ends': []})
        argv = ran[0]
        self.assertEqual(argv[:2], ['sudo', 'systemd-run'])
        for needed in ('--pipe', '--wait', 'ProtectSystem=strict', 'ProtectHome=read-only'):
            self.assertIn(needed, argv)
        self.assertEqual(argv[-1], 'preview')


class Gate(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('ws_provision_pv', ROOT / 'guest/provision.py')
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.mod.PREVIEW = []

    def test_a_command_that_is_not_listed_fails_instead_of_being_skipped(self):
        with mock.patch.object(self.mod.subprocess, 'run') as really:
            with self.assertRaises(self.mod.Unpredictable):
                self.mod.run(['rm', '-rf', '/x'])
            with self.assertRaises(self.mod.Unpredictable):
                self.mod.run(['systemctl', 'isolate', 'x'])
        really.assert_not_called()

    def test_a_restart_is_noted_and_not_done(self):
        with mock.patch.object(self.mod.subprocess, 'run') as really:
            self.mod.run(['systemctl', 'restart', 'lightdm.service'])
            self.mod.run(['systemctl', 'disable', '--now', 'workstation-kasm@ben.service'], check=False)
            self.mod.run(['systemctl', 'start', 'workstation-gate.service'])
        really.assert_not_called()
        self.assertEqual(self.mod.PREVIEW, ['lightdm.service', 'workstation-kasm@ben.service'])


class Upgrades(unittest.TestCase):
    def test_the_first_apply_tells_needrestart_before_it_installs_anything(self):
        # a workstation set up before has no such file yet: installing packages would restart its desktops
        gate = Gate('test_a_restart_is_noted_and_not_done')
        gate.setUp()
        mod = gate.mod
        mod.PREVIEW, mod.DRYRUN = None, True
        with tempfile.TemporaryDirectory() as tmp:
            mod.ROOT = tmp

            class Reached(Exception):
                pass

            def installing(doc):
                raise Reached(mod.p('/etc/needrestart/conf.d/50-workstation.conf').exists())
            with mock.patch.object(mod, 'install_packages', installing), self.assertRaises(Reached) as at:
                mod.apply(mod.validate(document()))
        self.assertEqual(at.exception.args, (True,))


class Plan(unittest.TestCase):
    def setUp(self):
        import os
        for name in ('WS_PW_ANNA', 'WS_PW_BEN', 'WS_PW_CARLA', 'WS_PVE_TOKEN'):
            os.environ[name] = 'x-' + name
        self.world = World()
        run_cli(self.world, 'apply')

    def texts(self):
        code, out = run_cli(self.world, 'plan')
        self.assertEqual(code, 0)
        return {s['target']: s['text'] for s in out['steps'] if s['kind'] == 'provision'}

    def test_plan_names_what_ends(self):
        self.world.previews['ws-games'] = {'ends': [SCREEN, 'workstation-kasm@ben.service', 'workstation-gate.service',
                                                  'systemd-networkd.service']}
        self.world.previews['ws-office'] = {'ends': []}
        texts = self.texts()
        self.assertIn('ends the session at the screen, ends the browser desktop of ben, '
                      'drops browser connections for a moment, interrupts the network for a moment', texts['ws-games'])
        self.assertIn('(ends no running session)', texts['ws-office'])

    def test_plan_says_when_it_cannot_tell(self):
        self.world.previews['ws-games'] = {'unpredictable': 'a command it does not know: rm'}
        self.assertIn('cannot be predicted (a command it does not know: rm)', self.texts()['ws-games'])

    def test_an_unreachable_guest_cannot_be_predicted(self):
        from workstation.ssh import RemoteError
        self.world.previews['ws-games'] = RemoteError('10.0.0.80: no route')
        self.assertIn('cannot be predicted (10.0.0.80: no route)', self.texts()['ws-games'])

    def test_a_stopped_vm_has_no_session_to_end(self):
        self.world.vms[9480]['status'] = 'stopped'
        self.assertNotIn('session', self.texts()['ws-games'])

    def test_a_vm_that_is_restarted_anyway_is_not_asked(self):
        from workstation import apply as ops
        from workstation.plan import Plan as Steps, Step
        steps = Steps([Step('set_network', 'ws-games', {'restart': True}), Step('provision', 'ws-games', {})],
                      [], {'workstations': {'ws-games': 'running'}})
        ops.preview_sessions(None, steps, None, None)  # neither the configuration nor the guest is needed
        self.assertEqual(steps.steps[1].detail, {})


if __name__ == '__main__':
    unittest.main()

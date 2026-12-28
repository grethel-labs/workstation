import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workstation.budget import check_budget  # noqa: E402
from workstation.config import SecretRef, load_config  # noqa: E402
from workstation.ssh import HostHelper, RemoteError, SshRunner  # noqa: E402

KNOWN = 'pve.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExampleExample00'


class SshRunnerTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        os.environ['WS_TEST_KEY'] = '-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----'

    def tearDown(self):
        self.state.cleanup()
        os.environ.pop('WS_TEST_KEY', None)

    def runner(self, known=KNOWN):
        return SshRunner('10.0.0.5', 'root', SecretRef('env', 'WS_TEST_KEY'), known, Path(self.state.name))

    def test_forget_host_key_drops_the_address(self):
        known = Path(self.state.name) / 'known_hosts'
        keys = {}
        for addr in ('10.0.0.5', '10.0.0.6'):
            d = tempfile.mkdtemp(dir=self.state.name)
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', f'{d}/k'], check=True)
            keys[addr] = Path(f'{d}/k.pub').read_text().split()[:2]
        known.write_text(''.join(f'{a} {" ".join(k)}\n' for a, k in keys.items()))
        subprocess.run(['ssh-keygen', '-q', '-H', '-f', str(known)], check=True, capture_output=True)
        self.runner(known=None).forget_host_key()
        left = subprocess.run(['ssh-keygen', '-F', '10.0.0.5', '-f', str(known)], capture_output=True, text=True)
        kept = subprocess.run(['ssh-keygen', '-F', '10.0.0.6', '-f', str(known)], capture_output=True, text=True)
        self.assertEqual(left.stdout.strip(), '')
        self.assertIn(keys['10.0.0.6'][1], kept.stdout)

    def test_forget_host_key_without_state_file(self):
        self.runner(known=None).forget_host_key()
        self.assertFalse((Path(self.state.name) / 'known_hosts').exists())

    def test_a_changed_host_key_is_explained_and_never_taken_over(self):
        stderr = ('@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.\n')
        for known, where in ((None, f'ssh-keygen -R 10.0.0.5 -f {self.state.name}/known_hosts'),
                             (KNOWN, 'known_hosts in the configuration')):
            runner = self.runner(known=known)
            for call in (lambda: runner.run(['true']), lambda: runner.copy(Path(__file__), '/tmp/x')):
                asked = []

                def fake_run(argv, **kw):
                    asked.append(argv[0])
                    return subprocess.CompletedProcess(argv, 255, '', stderr)
                with mock.patch.object(subprocess, 'run', fake_run), self.assertRaises(RemoteError) as caught:
                    call()
                text = str(caught.exception)
                self.assertIn('Host key verification failed', text)
                self.assertIn('nothing was changed', text)
                self.assertIn('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub', text)  # compare on the console
                self.assertIn(where, text)
                self.assertEqual(len(asked), 1)  # no second try, no forgetting

    def test_argv_and_stdin(self):
        seen = {}

        def fake_run(argv, **kw):
            seen['argv'] = argv
            seen['input'] = kw.get('input')
            i = argv.index('-i')
            seen['key_mode'] = oct(os.stat(argv[i + 1]).st_mode & 0o777)
            seen['key_file'] = argv[i + 1]
            kh = next(a for a in argv if a.startswith('UserKnownHostsFile='))
            seen['known'] = Path(kh.split('=', 1)[1]).read_text()
            return subprocess.CompletedProcess(argv, 0, stdout='{"ok": true}\n', stderr='')

        with mock.patch('subprocess.run', side_effect=fake_run):
            out = self.runner().run(['gpu', '9480', 'venus', '4096', '1'], stdin='top-secret-password')
        argv = seen['argv']
        self.assertEqual(out, '{"ok": true}\n')
        self.assertEqual(argv[0], 'ssh')
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertEqual(seen['known'].strip(), KNOWN)
        self.assertEqual(seen['key_mode'], '0o600')
        self.assertEqual(argv[-1], 'gpu 9480 venus 4096 1')
        self.assertEqual(argv[-2], 'root@10.0.0.5')
        self.assertEqual(seen['input'], 'top-secret-password')
        self.assertFalse(any('top-secret-password' in a for a in argv))
        self.assertFalse(os.path.exists(seen['key_file']), 'temporary key file must be removed')

    def test_accept_new_without_known_host(self):
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.runner(known=None).run(['true'])
        argv = run.call_args[0][0]
        self.assertIn('StrictHostKeyChecking=accept-new', argv)
        self.assertIn(f'UserKnownHostsFile={Path(self.state.name) / "known_hosts"}', argv)

    def test_failure_raises(self):
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 255, '', 'Permission denied\n')):
            with self.assertRaises(RemoteError) as ctx:
                self.runner().run(['facts'])
        self.assertIn('Permission denied', str(ctx.exception))

    def test_file_key_used_directly(self):
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('key')
        try:
            r = SshRunner('10.0.0.5', 'root', SecretRef('file', f.name), KNOWN, Path(self.state.name))
            with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
                r.run(['facts'])
            argv = run.call_args[0][0]
            self.assertEqual(argv[argv.index('-i') + 1], f.name)
            self.assertTrue(os.path.exists(f.name))
        finally:
            os.unlink(f.name)

    def test_host_helper_parses_json_and_refusal(self):
        r = self.runner()
        with mock.patch.object(SshRunner, 'run', return_value='{"gtt_total_mib": 1}\n'):
            self.assertEqual(HostHelper(r).facts(), {'gtt_total_mib': 1})
        err = RemoteError('helper refused', stdout='{"error": "VM 1 is not tagged workstation", "refused": true}')
        with mock.patch.object(SshRunner, 'run', side_effect=err):
            with self.assertRaises(RemoteError) as ctx:
                HostHelper(r).gpu(1, 'venus', 4096, 1)
        self.assertIn('not tagged workstation', str(ctx.exception))

    def test_host_helper_commands(self):
        r = self.runner()
        with mock.patch.object(SshRunner, 'run', return_value='{}') as run:
            h = HostHelper(r)
            h.gpu(9480, 'venus', 4096, 2)
            h.kiosk_set('10.0.0.80', ['HDMI-A-1', 'DP-1'], '1920x1080', 60)
            h.kiosk_off()
            h.kiosk_pair('10.0.0.80', '4711')
            h.kiosk_pair_status('10.0.0.80')
        cmds = [c[0][0] for c in run.call_args_list]
        self.assertEqual(cmds, [['gpu', '9480', 'venus', '4096', '2'],
                                ['kiosk', 'set', '10.0.0.80', 'HDMI-A-1,DP-1', '1920x1080', '60'],
                                ['kiosk', 'off'], ['kiosk', 'pair', '10.0.0.80', '4711'],
                                ['kiosk', 'pair-status', '10.0.0.80']])

    def test_host_helper_direct_display_and_usb(self):
        r = self.runner()
        with mock.patch.object(SshRunner, 'run', return_value='{}') as run:
            h = HostHelper(r)
            h.gpu(9481, 'venus', 2048, 1, 'spice', '3840x2160')
            h.kiosk_set('10.0.0.81', ['HDMI-A-1'], '3840x2160', 60, 'direct', 9481)
            h.usb(9481, ['248a:8208', '4842:0001'])
            h.usb(9481, [])
        cmds = [c[0][0] for c in run.call_args_list]
        self.assertEqual(cmds, [['gpu', '9481', 'venus', '2048', '1', 'spice', '3840x2160'],
                                ['kiosk', 'set', '10.0.0.81', 'HDMI-A-1', '3840x2160', '60', 'direct', '9481'],
                                ['usb', '9481', '248a:8208,4842:0001'], ['usb', '9481', 'none']])


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / 'examples/config.json')
        self.venus, self.virgl = self.cfg.workstations

    def facts(self, gtt_free, mem):
        return {'gtt_total_mib': 61440, 'gtt_used_mib': 61440 - gtt_free, 'mem_available_mib': mem}

    def test_fits(self):
        self.assertEqual(check_budget(self.facts(20000, 50000), [self.venus, self.virgl], 4096, 4096), [])

    def test_gtt_short(self):
        msgs = check_budget(self.facts(6000, 50000), [self.venus], 4096, 4096)
        self.assertEqual(len(msgs), 1)
        for number in ('4096', '6000'):
            self.assertIn(number, msgs[0])
        self.assertIn('GPU memory', msgs[0])

    def test_virgl_needs_no_gtt(self):
        self.assertEqual(check_budget(self.facts(0, 50000), [self.virgl], 4096, 4096), [])

    def test_memory_short(self):
        msgs = check_budget(self.facts(20000, 15000), [self.venus, self.virgl], 4096, 4096)
        self.assertEqual(len(msgs), 1)
        self.assertIn('memory', msgs[0])
        self.assertIn('15000', msgs[0])

    def test_no_gpu(self):
        msgs = check_budget({'gtt_total_mib': None, 'gtt_used_mib': None, 'mem_available_mib': 50000}, [self.venus], 4096, 4096)
        self.assertIn('no GPU', msgs[0])

    def test_two_venus_add_up(self):
        second = replace(self.venus, name='ws-two', vmid=9490)
        self.assertEqual(len(check_budget(self.facts(12000, 50000), [self.venus, second], 4096, 4096)), 1)


if __name__ == '__main__':
    unittest.main()

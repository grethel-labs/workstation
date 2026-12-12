import copy
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

from workstation.config import ConfigError, SecretRef, load_config  # noqa: E402

EXAMPLE = json.loads((ROOT / 'examples/config.json').read_text())


def load_dict(data):
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
        json.dump(data, f)
    try:
        return load_config(f.name)
    finally:
        os.unlink(f.name)


class ConfigTest(unittest.TestCase):
    def test_example_loads(self):
        cfg = load_config(ROOT / 'examples/config.json')
        self.assertEqual(len(cfg.workstations), 2)
        self.assertEqual(cfg.workstations[0].gpu.profile, 'venus')
        self.assertEqual(cfg.workstations[0].gpu.hostmem_mib, 4096)
        self.assertEqual(cfg.workstations[0].screens, 1)
        self.assertEqual(cfg.host_display.connectors, ['HDMI-A-1'])
        self.assertEqual(cfg.host_display.resolution, '1920x1080')
        self.assertEqual(cfg.host_display.fps, 60)
        self.assertEqual(cfg.gtt_margin_mib, 4096)
        self.assertEqual(cfg.mem_margin_mib, 4096)

    def test_secret_str_hides_value(self):
        ref = SecretRef('env', 'WS_TEST_SECRET')
        self.assertEqual(str(ref), '<secret env:WS_TEST_SECRET>')
        self.assertNotIn('hunter2', repr(ref))
        os.environ['WS_TEST_SECRET'] = 'hunter2'
        try:
            self.assertEqual(ref.resolve(), 'hunter2')
        finally:
            del os.environ['WS_TEST_SECRET']
        with self.assertRaises(ConfigError):
            ref.resolve()
        with tempfile.NamedTemporaryFile('w', delete=False) as f:
            f.write('s3cret\n')
        try:
            self.assertEqual(SecretRef('file', f.name).resolve(), 's3cret')
        finally:
            os.unlink(f.name)
        with self.assertRaises(ConfigError):
            SecretRef('file', '/nonexistent/secret').resolve()

    def test_rejects(self):
        def m(fn):
            d = copy.deepcopy(EXAMPLE)
            fn(d)
            return d
        ws = lambda d: d['workstations'][0]  # noqa: E731
        cases = {
            'bad name': m(lambda d: ws(d).update(name='Bad_Name')),
            'duplicate vmid': m(lambda d: d['workstations'][1].update(vmid=9480)),
            'duplicate name': m(lambda d: d['workstations'][1].update(name='ws-games')),
            'two console users': m(lambda d: ws(d)['users'][1].update(console=True)),
            'profile': m(lambda d: ws(d)['gpu'].update(profile='cuda')),
            'hostmem small': m(lambda d: ws(d)['gpu'].update(hostmem_mib=256)),
            'screens': m(lambda d: ws(d).update(screens=5)),
            'connector': m(lambda d: d['host_display'].update(connectors=['HDMI-A-1;x'])),
            'venus without host channel': m(lambda d: d['proxmox'].pop('host_channel') and d.pop('host_display')),
            'host display without host channel': m(lambda d: (d['proxmox'].pop('host_channel'), ws(d).update(gpu={'profile': 'virgl'}))),
            'host display unknown workstation': m(lambda d: d['host_display'].update(workstation='nope')),
            'http url': m(lambda d: d['proxmox'].update(url='http://pve:8006')),
            'cidr': m(lambda d: ws(d)['browser'].update(allowed_networks=['10.0.0.0/33'])),
            'plain password': m(lambda d: ws(d)['users'][0].update(password='hunter2')),
            'bad ref scheme': m(lambda d: ws(d)['users'][0].update(password={'ref': 'vault:x'})),
            'unknown top key': m(lambda d: d.update(extra=1)),
            'unknown nested key': m(lambda d: ws(d)['gpu'].update(color='red')),
            'bad user name': m(lambda d: ws(d)['users'][0].update(name='Anna B')),
            'no users': m(lambda d: ws(d).update(users=[])),
            'vmid range': m(lambda d: ws(d).update(vmid=5)),
            'wrong service': m(lambda d: d.update(service='other')),
            'no fingerprint or ca': m(lambda d: d['proxmox'].pop('tls_fingerprint')),
            'bad fingerprint': m(lambda d: d['proxmox'].update(tls_fingerprint='AA:BB')),
            'tls cert without key': m(lambda d: ws(d)['browser'].update(tls_cert={'ref': 'file:/x'})),
            'screens without stream': m(lambda d: (ws(d).update(screens=2), ws(d)['stream'].update(enabled=False))),
            'resolution': m(lambda d: d['host_display'].update(resolution='big')),
            'fps': m(lambda d: d['host_display'].update(fps=500)),
        }
        for label, data in cases.items():
            with self.subTest(label):
                with self.assertRaises(ConfigError):
                    load_dict(data)

    def test_several_console_screens_not_supported_yet(self):
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['screens'] = 2
        with self.assertRaises(ConfigError) as ctx:
            load_dict(d)
        self.assertIn('browser windows', str(ctx.exception))

    def test_console_user_browser_default_false(self):
        cfg = load_config(ROOT / 'examples/config.json')
        anna, ben = cfg.workstations[0].users
        self.assertTrue(anna.console)
        self.assertFalse(anna.browser)
        self.assertTrue(ben.browser)
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][0]['browser'] = True
        self.assertTrue(load_dict(d).workstations[0].users[0].browser)

    def test_virgl_hostmem_is_zero(self):
        cfg = load_config(ROOT / 'examples/config.json')
        self.assertEqual(cfg.workstations[1].gpu.hostmem_mib, 0)

    def test_null_host_display(self):
        d = copy.deepcopy(EXAMPLE)
        d['host_display'] = None
        self.assertIsNone(load_dict(d).host_display)


class ValidateCliTest(unittest.TestCase):
    def run_service(self, config):
        return subprocess.run([str(ROOT / 'bin/service'), 'validate', '--config', str(config), '--format', 'json'],
                              capture_output=True, text=True)

    def test_validate_example(self):
        p = self.run_service(ROOT / 'examples/config.json')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {'operation': 'validate', 'result': 'valid', 'service': 'workstation', 'workstations': 2})

    def test_validate_broken(self):
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['gpu']['profile'] = 'cuda'
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(d, f)
        try:
            p = self.run_service(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)['result'], 'invalid_config')


if __name__ == '__main__':
    unittest.main()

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

    def test_browser_quality(self):
        self.assertEqual(load_config(ROOT / 'examples/config.json').workstations[0].browser.quality, 'wan')
        for q in ('off', 'lan', 'wan', 'mobile'):
            d = copy.deepcopy(EXAMPLE)
            d['workstations'][0]['browser']['quality'] = q
            self.assertEqual(load_dict(d).workstations[0].browser.quality, q)
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['browser']['quality'] = 'fast'
        with self.assertRaises(ConfigError) as ctx:
            load_dict(d)
        self.assertIn('browser.quality', str(ctx.exception))

    def test_stream_encoder_settings(self):
        stream = load_dict(copy.deepcopy(EXAMPLE)).workstations[0].stream
        self.assertEqual((stream.encoder_preset, stream.encoder_threads), ('superfast', 2))
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['stream'].update(encoder_preset='veryfast', encoder_threads=8)
        stream = load_dict(d).workstations[0].stream
        self.assertEqual((stream.encoder_preset, stream.encoder_threads), ('veryfast', 8))
        for key, bad in (('encoder_preset', 'placebo'), ('encoder_threads', 0), ('encoder_threads', 17)):
            d = copy.deepcopy(EXAMPLE)
            d['workstations'][0]['stream'][key] = bad
            with self.assertRaises(ConfigError) as ctx:
                load_dict(d)
            self.assertIn(f'stream.{key}', str(ctx.exception))
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['browser']['encoder_preset'] = 'veryfast'
        with self.assertRaises(ConfigError):
            load_dict(d)

    def test_console_users(self):
        d = copy.deepcopy(EXAMPLE)
        w = d['workstations'][0]
        self.assertEqual(load_dict(d).workstations[0].console_users, ['ben'])
        self.assertFalse(load_dict(d).workstations[0].follow_console)
        w['follow_console'] = True
        ws = load_dict(d).workstations[0]
        self.assertEqual((ws.console_users, ws.follow_console), (['ben'], True))
        w['console_users'] = ['nobody']
        with self.assertRaises(ConfigError):
            load_dict(d)
        w['console_users'] = []
        with self.assertRaises(ConfigError):  # follow needs two users who may hold the console
            load_dict(d)

    def test_one_desktop(self):
        d = copy.deepcopy(EXAMPLE)
        w = d['workstations'][0]
        w['one_desktop'] = True
        ws = load_dict(d).workstations[0]
        self.assertTrue(ws.one_desktop and ws.follow_console)  # entries for every holder come with it
        w['console_users'] = []
        with self.assertRaises(ConfigError):  # nothing to hand over with one holder
            load_dict(d)

    def test_egress_names_networks_and_ports_and_who_is_not_limited(self):
        d = copy.deepcopy(EXAMPLE)
        w = d['workstations'][0]
        w['egress'] = {'blocked': [{'to': '10.0.0.1', 'ports': [22, 8006]}, {'to': 'fd00:1::/64'}]}
        w['users'][0]['full_egress'] = True
        ws = load_dict(d).workstations[0]
        self.assertEqual(ws.egress_blocked, [{'to': '10.0.0.1/32', 'ports': [22, 8006]}, {'to': 'fd00:1::/64', 'ports': []}])
        self.assertEqual([u.full_egress for u in ws.users][:2], [True, False])
        self.assertEqual(load_dict(EXAMPLE).workstations[0].egress_blocked, [])

    def test_egress_takes_no_names_and_nothing_half_written(self):
        for bad in ({'to': 'pve.example.org'}, {'to': '10.0.0.1/24'}, {'to': '10.0.0.1', 'ports': []},
                    {'to': '10.0.0.1', 'ports': [0]}, {'to': '10.0.0.1', 'ports': ['22']}, {'to': 'fe80::1%eth0'},
                    {'ports': [22]}, {'to': '10.0.0.1', 'port': 22}):
            d = copy.deepcopy(EXAMPLE)
            d['workstations'][0]['egress'] = {'blocked': [bad]}
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load_dict(d)
        d = copy.deepcopy(EXAMPLE)
        d['workstations'][0]['users'][0]['full_egress'] = True
        with self.assertRaises(ConfigError):  # without a list there is nothing to be excepted from
            load_dict(d)

    def test_one_desktop_needs_the_browser(self):
        d = copy.deepcopy(EXAMPLE)
        w = d['workstations'][0]
        w['one_desktop'] = True
        w['browser'] = {'enabled': False}
        with self.assertRaises(ConfigError):
            load_dict(d)

    def test_console_users_need_a_stream(self):
        d = copy.deepcopy(EXAMPLE)
        w = d['workstations'][0]
        w['console_users'] = ['ben']
        w['stream'] = {'enabled': False}
        with self.assertRaises(ConfigError):
            load_dict(d)

    def test_virgl_hostmem_is_zero(self):
        cfg = load_config(ROOT / 'examples/config.json')
        self.assertEqual(cfg.workstations[1].gpu.hostmem_mib, 0)

    def test_null_host_display(self):
        d = copy.deepcopy(EXAMPLE)
        d['host_display'] = None
        self.assertIsNone(load_dict(d).host_display)


def tv_config():
    d = copy.deepcopy(EXAMPLE)
    tv = d['workstations'][1]
    tv.update(session='tv', reserved_cores=2, memory_min_mib=4096, mood='ocean',
              usb={'host_devices': ['248a:8208', '4842:0001']},
              tv={'apps': ['jellyfin', 'youtube', 'netflix'], 'jellyfin_url': 'https://jellyfin.example.internal'},
              ambilight={'wled': '10.0.0.50'}, cec={'enabled': True})
    tv['users'][0]['console'] = True
    tv['browser']['mirror_console'] = True
    d['host_display'] = {'workstation': tv['name'], 'connectors': ['HDMI-A-1'], 'mode': 'direct',
                         'resolution': '3840x2160'}
    return d


class ProfilesConfigTest(unittest.TestCase):
    def test_defaults_keep_0_1_meaning(self):
        ws = load_config(ROOT / 'examples/config.json').workstations[0]
        self.assertIsNone(ws.reserved_cores)
        self.assertIsNone(ws.memory_min_mib)
        self.assertEqual(ws.session, 'desktop')
        self.assertEqual(ws.bundles, [])
        self.assertIsNone(ws.mood)
        self.assertEqual(ws.usb.host_devices, [])
        self.assertEqual(ws.usb.remote, 'off')
        self.assertIsNone(ws.ambilight)
        self.assertFalse(ws.cec)
        self.assertFalse(ws.browser.mirror_console)
        self.assertEqual(load_config(ROOT / 'examples/config.json').host_display.mode, 'stream')

    def test_timezone(self):
        self.assertIsNone(load_config(ROOT / 'examples/config.json').defaults.timezone)
        d = copy.deepcopy(EXAMPLE)
        d['defaults']['timezone'] = 'Europe/Berlin'
        self.assertEqual(load_dict(d).defaults.timezone, 'Europe/Berlin')
        d['defaults']['timezone'] = '../etc/passwd'
        with self.assertRaises(ConfigError):
            load_dict(d)

    def test_tv_settings(self):
        cfg = load_dict(tv_config())
        tv = cfg.workstations[1]
        self.assertEqual((tv.session, tv.reserved_cores, tv.memory_min_mib, tv.mood), ('tv', 2, 4096, 'ocean'))
        self.assertEqual(tv.usb.host_devices, ['248a:8208', '4842:0001'])
        self.assertEqual(tv.tv.apps, ['jellyfin', 'youtube', 'netflix'])
        self.assertEqual(tv.ambilight.wled, '10.0.0.50')
        self.assertEqual(len(tv.ambilight.edges), 5)  # the owner's 240-LED layout is the default
        self.assertEqual(sum(e['count'] for e in tv.ambilight.edges), 240)
        self.assertTrue(tv.cec)
        self.assertTrue(tv.browser.mirror_console)
        self.assertEqual(cfg.host_display.mode, 'direct')

    def test_direct_display_needs_no_stream(self):
        d = tv_config()
        d['workstations'][1]['stream'] = {'enabled': False}
        self.assertEqual(load_dict(d).host_display.mode, 'direct')

    def test_rejects(self):
        def m(fn):
            d = tv_config()
            fn(d)
            return d
        tv = lambda d: d['workstations'][1]  # noqa: E731
        cases = {
            'reserved over cores': m(lambda d: tv(d).update(reserved_cores=5)),
            'balloon over memory': m(lambda d: tv(d).update(memory_min_mib=99999)),
            'unknown bundle': m(lambda d: tv(d).update(bundles=['warez'])),
            'unknown session': m(lambda d: tv(d).update(session='kiosk')),
            'unknown mood': m(lambda d: tv(d).update(mood='grumpy')),
            'tv without console user': m(lambda d: tv(d)['users'][0].update(console=False)),
            'bad usb id': m(lambda d: tv(d)['usb'].update(host_devices=['248a:820'])),
            'too many usb': m(lambda d: tv(d)['usb'].update(host_devices=['0001:0001', '0001:0002', '0001:0003', '0001:0004', '0001:0005'])),
            'duplicate usb': m(lambda d: tv(d)['usb'].update(host_devices=['248a:8208', '248a:8208'])),
            'usb remote mode': m(lambda d: tv(d)['usb'].update(remote='magic')),
            'unknown app': m(lambda d: tv(d)['tv'].update(apps=['popcorntime'])),
            'tv settings on desktop': m(lambda d: tv(d).update(session='desktop')),
            'display mode': m(lambda d: d['host_display'].update(mode='hologram')),
            'stream mode needs stream': m(lambda d: (d['host_display'].update(mode='stream'), tv(d).update(stream={'enabled': False}))),
            'openbao ref without section': m(lambda d: tv(d)['users'][0].update(password={'ref': 'openbao:opstend/apps/workstation/tv#password'})),
            'bad openbao ref': m(lambda d: (d.update(openbao={'url': 'https://bao.example:8200', 'tls_ca': '/etc/ca.pem', 'token': {'ref': 'file:/t'}}),
                                            tv(d)['users'][0].update(password={'ref': 'openbao:no-field'}))),
            'edge count': m(lambda d: tv(d)['ambilight'].update(edges=[{'side': 'top', 'count': 0, 'direction': 'left_to_right'}])),
        }
        for label, data in cases.items():
            with self.subTest(label):
                with self.assertRaises(ConfigError):
                    load_dict(data)

    def test_browser_sign_in(self):
        d = copy.deepcopy(EXAMPLE)
        self.assertIsNone(load_dict(d).workstations[0].browser.sign_in)
        d['workstations'][0]['browser']['sign_in'] = {'check': 'https://ws.example.org/outpost.goauthentik.io/auth/caddy'}
        found = load_dict(d).workstations[0].browser.sign_in
        self.assertEqual(found.check, 'https://ws.example.org/outpost.goauthentik.io/auth/caddy')
        self.assertEqual(found.user_header, 'X-Authentik-Username')
        for bad in ({'check': 'http://ws.example.org/check'}, {'check': 'https://ws.example.org/check', 'user_header': 'Cookie'},
                    {'check': 'https://ws.example.org/check', 'other': 1}):
            d['workstations'][0]['browser']['sign_in'] = bad
            with self.subTest(bad), self.assertRaises(ConfigError):
                load_dict(d)

    def test_openbao_reference(self):
        d = tv_config()
        d['openbao'] = {'url': 'https://bao.example:8200', 'tls_ca': '/etc/ca.pem', 'token': {'ref': 'file:/run/bao-token'}}
        d['workstations'][1]['users'][0]['password'] = {'ref': 'openbao:opstend/apps/workstation/tv#password'}
        cfg = load_dict(d)
        ref = cfg.workstations[1].users[0].password
        self.assertEqual(str(ref), '<secret openbao:opstend/apps/workstation/tv#password>')
        self.assertEqual(cfg.openbao.url, 'https://bao.example:8200')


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

import copy
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'guest'))

import apps as appslib  # noqa: E402
import test_apps  # noqa: E402
import test_guest  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from workstation.config import ConfigError  # noqa: E402

document = test_guest.document
KEY = 'gwk_' + 'A' * 43
CA = '-----BEGIN CERTIFICATE-----\n' + 'MIIB' * 20 + '\n-----END CERTIFICATE-----\n'
GATEWAY = {'url': 'https://10.10.1.3:9445', 'ca': CA, 'keys': {'ben': KEY}, 'models': ['qwen4', 'codex-fast']}
USERS = ['anna', 'ben', 'carl']


class AgentCatalog(unittest.TestCase):
    def test_catalog_entries_validate(self):
        specs = appslib.validate([{'id': i} for i in ('claude-code', 'claude-desktop', 'codex', 'chatgpt-desktop', 'opencode')], USERS)
        by = {s['id']: s for s in specs}
        self.assertEqual(by['claude-code']['apt'], ['claude-code'])
        self.assertEqual(by['claude-code']['apt_repo']['uri'], 'https://downloads.claude.ai/claude-code/apt/stable')
        self.assertEqual(by['claude-desktop']['apt'], ['claude-desktop'])
        self.assertEqual(by['claude-desktop']['dock'], 'com.anthropic.Claude.desktop')
        self.assertEqual(by['codex']['binary'][0]['name'], 'codex')
        self.assertEqual(by['opencode']['binary'][0]['dir'], 'lib')
        self.assertEqual(by['chatgpt-desktop']['deb']['package'], 'chatgpt')
        self.assertFalse(any(s['update'] for s in specs))

    def test_every_pin_is_checked_and_https(self):
        for name, base in appslib.CATALOG.items():
            for item in base.get('binary', []):
                self.assertRegex(item['sha256'], r'^[0-9a-f]{64}$', name)
                self.assertTrue(item['url'].startswith('https://'), name)
            if base.get('deb'):
                self.assertRegex(base['deb']['sha256'], r'^[0-9a-f]{64}$', name)
            if base.get('apt_repo'):
                self.assertRegex(base['apt_repo']['key_sha256'], r'^[0-9a-f]{64}$', name)

    def test_rejects(self):
        bad = {
            'binary without checksum': {'id': 'my-cli', 'binary': [{'url': 'https://e.org/a', 'name': 'a-cli'}]},
            'binary over http': {'id': 'my-cli', 'binary': [{'url': 'http://e.org/a', 'sha256': 'a' * 64, 'name': 'a-cli'}]},
            'member of a plain file': {'id': 'my-cli', 'binary': [{'url': 'https://e.org/a', 'sha256': 'a' * 64, 'name': 'a-cli', 'member': 'x'}]},
            'member escaping': {'id': 'my-cli', 'binary': [{'url': 'https://e.org/a.tar.gz', 'sha256': 'a' * 64, 'name': 'a-cli', 'member': '../x'}]},
            'bad dir': {'id': 'my-cli', 'binary': [{'url': 'https://e.org/a', 'sha256': 'a' * 64, 'name': 'a-cli', 'dir': '/etc'}]},
            'launcher with shell': {'id': 'my-cli', 'launcher': {'name': 'x', 'exec': ['sh', '-c', 'rm -rf /;']}},
            'update not boolean': {'id': 'codex', 'update': 'yes'},
            'catalog app with own binary': {'id': 'codex', 'binary': []},
            'opencode: gateway over http': {'id': 'opencode', 'users': ['ben'], 'options': {'gateway': dict(GATEWAY, url='http://10.10.1.3:9445')}},
            'opencode: gateway with a path': {'id': 'opencode', 'options': {'gateway': dict(GATEWAY, url='https://10.10.1.3:9445/v1')}},
            'opencode: key of the wrong shape': {'id': 'opencode', 'options': {'gateway': dict(GATEWAY, keys={'ben': 'sk-123'})}},
            'opencode: key for a stranger': {'id': 'opencode', 'options': {'gateway': dict(GATEWAY, keys={'mallory': KEY})}},
            'opencode: no keys': {'id': 'opencode', 'options': {'gateway': dict(GATEWAY, keys={})}},
        }
        for name, entry in bad.items():
            with self.subTest(name), self.assertRaises(appslib.Invalid):
                appslib.normalize(entry, USERS)


class AgentsOnTheGuest(test_guest.ProvisionDryRun):
    def doc(self, **gw):
        gateway = dict(GATEWAY, **gw)
        return document(apps=[{'id': 'claude-code', 'update': True}, {'id': 'claude-desktop'}, {'id': 'codex'},
                              {'id': 'chatgpt-desktop'}, {'id': 'opencode', 'options': {'gateway': gateway}}])

    def test_packages_binaries_and_launchers(self):
        self.run_provision(self.doc())
        argv = [c['argv'] for c in self.commands()]
        install = next(a for a in argv if a[:2] == ['apt-get', 'install'] and 'xfce4' in a)
        self.assertIn('claude-code', install)
        self.assertIn('claude-desktop', install)
        self.assertIn(['apt-get', 'install', '-y', '-q', '--only-upgrade', 'claude-code'], argv)
        for name in ('claude-code', 'claude-desktop'):
            self.assertIn(f'signed-by=/usr/share/keyrings/ws-{name}.asc', self.read(f'/etc/apt/sources.list.d/ws-{name}.list'))
        self.assertIn(['download', 'https://downloads.claude.ai/keys/claude-code.asc', '/usr/share/keyrings/ws-claude-code.asc'], argv)
        self.assertIn(['apt-get', 'install', '-y', '-q', '/var/cache/workstation/chatgpt.deb'], argv)
        self.assertTrue(any(a[0] == 'download' and a[2] == '/usr/local/bin/codex' for a in argv))
        self.assertTrue(any(a[0] == 'download' and a[2] == '/usr/local/lib/workstation/bin/opencode' for a in argv))
        desktop = self.read('/usr/share/applications/ws-codex.desktop')
        self.assertIn('Exec=codex', desktop)
        self.assertIn('Terminal=true', desktop)
        self.assertFalse(self.exists('/usr/share/applications/ws-claude-desktop.desktop'))

    def test_second_apply_installs_no_binary_again(self):
        doc = self.doc()
        self.run_provision(doc)
        self.log.unlink()
        self.run_provision(doc)
        argv = [c['argv'] for c in self.commands()]
        self.assertFalse(any(a[0] == 'download' and a[2] == '/usr/local/bin/codex' for a in argv))

    def test_changed_pin_replaces_binary(self):
        item = {'url': 'https://e.org/x', 'sha256': 'a' * 64, 'name': 'my-cli'}
        self.run_provision(document(apps=[{'id': 'my-cli', 'binary': [item]}]))
        self.log.unlink()
        self.run_provision(document(apps=[{'id': 'my-cli', 'binary': [dict(item, sha256='b' * 64)]}]))
        self.assertIn(['download', 'https://e.org/x', '/usr/local/bin/my-cli'], [c['argv'] for c in self.commands()])

    def test_opencode_only_for_users_with_a_key(self):
        self.run_provision(self.doc())
        path = '/home/ben/.config/opencode/opencode.json'
        config = json.loads(self.read(path))
        provider = config['provider']['opstend']
        self.assertEqual(provider['options'], {'baseURL': 'https://10.10.1.3:9445/v1', 'apiKey': KEY})
        self.assertEqual(sorted(provider['models']), ['codex-fast', 'qwen4'])
        self.assertEqual(config['model'], 'opstend/qwen4')
        self.assertEqual(stat.S_IMODE((self.root / path.lstrip('/')).stat().st_mode), 0o600)
        for user in ('anna', 'carl'):
            self.assertFalse(self.exists(f'/home/{user}/.config/opencode/opencode.json'))
        wrapper = self.read('/usr/local/bin/opencode')
        self.assertIn('NODE_EXTRA_CA_CERTS=/etc/workstation/ai/gateway-ca.pem', wrapper)
        self.assertIn('exec /usr/local/lib/workstation/bin/opencode', wrapper)
        self.assertEqual(self.read('/etc/workstation/ai/gateway-ca.pem'), CA)

    def test_key_never_reaches_commands_state_or_logs(self):
        self.run_provision(self.doc())
        self.assertNotIn(KEY, json.dumps(self.commands()))
        for f in (self.root / 'var/lib/workstation').rglob('*'):
            if f.is_file():
                self.assertNotIn(KEY, f.read_text(errors='ignore'), f)
        hits = [str(f) for f in self.root.rglob('*') if f.is_file() and KEY in f.read_text(errors='ignore')]
        self.assertEqual(hits, [str(self.root / 'home/ben/.config/opencode/opencode.json')])

    def test_opencode_without_gateway_is_only_the_program(self):
        self.run_provision(document(apps=[{'id': 'opencode'}]))
        self.assertIn('exec /usr/local/lib/workstation/bin/opencode', self.read('/usr/local/bin/opencode'))
        self.assertNotIn('NODE_EXTRA_CA_CERTS', self.read('/usr/local/bin/opencode'))
        self.assertFalse(self.exists('/home/ben/.config/opencode/opencode.json'))


class AgentConfig(unittest.TestCase):
    def config(self, gateway):
        data = copy.deepcopy(EXAMPLE)
        data['workstations'][0]['apps'] = [{'id': 'opencode', 'users': ['ana'], 'options': {'gateway': gateway}}]
        return data

    def setUp(self):
        users = EXAMPLE['workstations'][0]['users']
        self.user = users[0]['name']
        self.tmp = tempfile.TemporaryDirectory()
        env = mock.patch.dict(os.environ, {u['password']['ref'].split(':', 1)[1]: 'pw' for u in users if u['password']['ref'].startswith('env:')})
        env.start()
        self.addCleanup(env.stop)
        self.keyfile = Path(self.tmp.name) / 'key'
        self.keyfile.write_text(KEY + '\n')
        self.cafile = Path(self.tmp.name) / 'ca.pem'
        self.cafile.write_text(CA)
        os.chmod(self.keyfile, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def gateway(self):
        return {'url': 'https://10.10.1.3:9445', 'ca': {'ref': f'file:{self.cafile}'},
                'keys': {self.user: {'ref': f'file:{self.keyfile}'}}}

    def make(self):
        data = self.config(self.gateway())
        data['workstations'][0]['apps'][0]['users'] = [self.user]
        return load_dict(data)

    def test_secrets_are_resolved_only_for_the_guest_document(self):
        from workstation.guest import guest_document
        cfg = self.make()
        ws = cfg.workstations[0]
        self.assertNotIn(KEY, repr(ws.apps))
        self.assertNotIn(KEY, json.dumps(ws.apps, default=str))
        doc = guest_document(ws, cfg.provisioning)
        gw = doc['apps'][0]['options']['gateway']
        self.assertEqual(gw['keys'], {self.user: KEY})
        self.assertEqual(gw['ca'], CA.strip())
        appslib.validate(doc['apps'], [u['name'] for u in doc['users']])  # the guest accepts what the host sends

    def test_key_in_the_json_config_is_refused_by_shape_only_for_refs(self):
        data = self.config(self.gateway())
        data['workstations'][0]['apps'][0]['users'] = [self.user]
        data['workstations'][0]['apps'][0]['options']['gateway']['keys'] = {self.user: 'sk-live-123'}
        with self.assertRaises(ConfigError):
            load_dict(data)

    def test_openbao_ref_needs_the_openbao_section(self):
        data = self.config(self.gateway())
        data['workstations'][0]['apps'][0]['users'] = [self.user]
        data['workstations'][0]['apps'][0]['options']['gateway']['keys'] = {self.user: {'ref': 'openbao:opstend/apps/ws/ben#key'}}
        if 'openbao' not in data:
            with self.assertRaises(ConfigError):
                load_dict(data)


if __name__ == '__main__':
    unittest.main()

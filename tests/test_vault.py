import copy
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from fakepve import have_openssl  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from test_openbao import TOKEN, FakeBao  # noqa: E402
from workstation import cli  # noqa: E402
from workstation.config import ConfigError  # noqa: E402
from workstation.vault import vault_password  # noqa: E402

BAO = {'url': 'https://bao.example:8200', 'tls_ca': '/etc/ca.pem', 'token': {'ref': 'file:/run/bao-token'}}
CHROME = {'id': 'google-chrome', 'options': {'bitwarden_server': 'https://vault.example.org'}}


def document(unlock='auto', apps=None, bao=True, **user):
    d = copy.deepcopy(EXAMPLE)
    if bao:
        d['openbao'] = dict(BAO)
    ws = d['workstations'][0]  # ws-games, users anna and ben
    ws['users'][1].update(vault_unlock=unlock, **user)
    ws['apps'] = [CHROME] if apps is None else apps
    return d


class VaultUnlockConfig(unittest.TestCase):
    def test_default_is_off(self):
        cfg = load_dict(copy.deepcopy(EXAMPLE))
        self.assertTrue(all(u.vault_unlock == 'off' and u.vault_password is None for w in cfg.workstations for u in w.users))

    def test_auto_gets_the_default_reference(self):
        user = load_dict(document()).workstations[0].users[1]
        self.assertEqual(user.vault_unlock, 'auto')
        self.assertEqual(str(user.vault_password), '<secret openbao:opstend/apps/workstation/ws-games/ben#vault>')

    def test_own_reference(self):
        user = load_dict(document(vault_password={'ref': 'openbao:opstend/apps/workstation/x/ben#masterpw'})).workstations[0].users[1]
        self.assertEqual(str(user.vault_password), '<secret openbao:opstend/apps/workstation/x/ben#masterpw>')

    def test_rejects(self):
        bad = {
            'unknown value': document('sometimes'),
            'no openbao section': document(bao=False),
            'no extension configured': document(apps=[{'id': 'google-chrome'}]),
            'no chrome at all': document(apps=[]),
            'reference without auto': document('off', vault_password={'ref': 'openbao:opstend/apps/workstation/x/ben#v'}),
            'reference not in openbao': document(vault_password={'ref': 'env:VAULT_PW'}),
        }
        for name, doc in bad.items():
            with self.subTest(name), self.assertRaises(ConfigError):
                load_dict(doc)

    def test_guest_never_gets_the_master_password(self):
        from workstation.guest import guest_document
        cfg = load_dict(document())
        os.environ.setdefault('WS_PW_ANNA', 'x')
        os.environ.setdefault('WS_PW_BEN', 'y')
        doc = guest_document(cfg.workstations[0], cfg.provisioning)
        ben = next(u for u in doc['users'] if u['name'] == 'ben')
        self.assertEqual(ben['vault_unlock'], 'auto')
        self.assertNotIn('vault_password', ben)
        self.assertEqual(next(u for u in doc['users'] if u['name'] == 'anna')['vault_unlock'], 'off')


@unittest.skipUnless(have_openssl(), 'openssl is needed for the fake OpenBao')
class VaultPassword(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBao()
        (self.fake.dir / 'token').write_text(TOKEN + '\n')
        doc = document()
        doc['openbao'] = {'url': self.fake.url, 'tls_fingerprint': self.fake.fingerprint,
                          'token': {'ref': f'file:{self.fake.dir / "token"}'}}
        self.cfg = load_dict(doc)
        self.fake.kv['apps/workstation/ws-games/ben'] = {'password': 'login-pw'}

    def tearDown(self):
        self.fake.close()

    def test_made_once_and_kept(self):
        first, created = vault_password(self.cfg, 'ws-games', 'ben')
        self.assertTrue(created)
        self.assertGreaterEqual(len(first), 32)
        self.assertEqual(self.fake.kv['apps/workstation/ws-games/ben'], {'password': 'login-pw', 'vault': first})  # login password kept
        second, created = vault_password(self.cfg, 'ws-games', 'ben')
        self.assertFalse(created)
        self.assertEqual(second, first)

    def test_not_for_users_without_auto(self):
        for who in ('anna', 'nobody'):
            with self.subTest(who), self.assertRaises(ConfigError):
                vault_password(self.cfg, 'ws-games', who)
        with self.assertRaises(ConfigError):
            vault_password(self.cfg, 'nothing', 'ben')

    def test_command_prints_the_password_only_in_the_human_format(self):
        path = self.fake.dir / 'config.json'
        doc = document()
        doc['openbao'] = {'url': self.fake.url, 'tls_fingerprint': self.fake.fingerprint, 'token': {'ref': f'file:{self.fake.dir / "token"}'}}
        path.write_text(json.dumps(doc))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(['vault-password', '--config', str(path), '--only', 'ws-games', '--user', 'ben'])
        self.assertEqual(code, cli.OK)
        self.assertEqual(out.getvalue().strip(), self.fake.kv['apps/workstation/ws-games/ben']['vault'])
        self.assertIn('Made just now', err.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(['vault-password', '--config', str(path), '--only', 'ws-games', '--user', 'ben', '--format', 'json'])
        self.assertEqual(code, cli.INVALID)
        self.assertNotIn(self.fake.kv['apps/workstation/ws-games/ben']['vault'], out.getvalue())


if __name__ == '__main__':
    unittest.main()

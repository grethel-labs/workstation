import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'guest'))

from workstation.config import ConfigError  # noqa: E402
from workstation.guest import guest_document  # noqa: E402
from test_config import EXAMPLE, load_dict  # noqa: E402
from test_guest import PROVISION, document  # noqa: E402
import directory as dirlib  # noqa: E402

DIRECTORY = {'realm': 'IPA.HOME.ARPA', 'server': 'ipa01.ipa.home.arpa', 'address': '10.96.0.10',
             'otp': {'ref': 'env:WS_TEST_OTP'}}
GUEST_DIR = {'realm': 'IPA.HOME.ARPA', 'domain': 'ipa.home.arpa', 'server': 'ipa01.ipa.home.arpa', 'address': '10.96.0.10',
             'fqdn': 'ws-games.ipa.home.arpa', 'otp': 'Zk3pQ9xTn2'}


def with_directory(users=None, extra=None):
    data = copy.deepcopy(EXAMPLE)
    w = data['workstations'][0]
    w['directory'] = copy.deepcopy(DIRECTORY)
    w.pop('console_users', None), w.pop('follow_console', None)
    w['users'] = users or [{'name': 'tgrethel', 'directory': True, 'console': True}]
    w['browser']['sign_in'] = {'check': 'https://ws.example.org/outpost.goauthentik.io/auth/caddy'}
    w.update(extra or {})
    return data


class DirectoryConfig(unittest.TestCase):
    def test_loads(self):
        ws = load_dict(with_directory()).workstations[0]
        self.assertTrue(ws.users[0].directory)
        self.assertIsNone(ws.users[0].password)
        self.assertEqual(ws.fqdn, 'ws-games.ipa.home.arpa')
        self.assertEqual(ws.directory.realm, 'IPA.HOME.ARPA')

    def test_local_workstation_is_unchanged(self):
        ws = load_dict(EXAMPLE).workstations[0]
        self.assertIsNone(ws.directory)
        self.assertEqual(ws.fqdn, 'ws-games')
        self.assertFalse(any(u.directory for u in ws.users))

    def test_mixed_users_are_allowed(self):
        users = [{'name': 'tgrethel', 'directory': True, 'console': True},
                 {'name': 'ben', 'password': {'ref': 'env:WS_PW_BEN'}}]
        ws = load_dict(with_directory(users)).workstations[0]
        self.assertEqual([u.directory for u in ws.users], [True, False])

    def test_bad_configs_are_refused(self):
        local = {'name': 'ben', 'password': {'ref': 'env:WS_PW_BEN'}}
        bad = [
            with_directory([{'name': 'tgrethel', 'directory': True, 'password': {'ref': 'env:X'}}]),
            with_directory([{'name': 'tgrethel'}]),
            with_directory([local]),  # a directory section and nobody from it
            with_directory(extra={'directory': {**DIRECTORY, 'realm': 'ipa home'}}),
            with_directory(extra={'directory': {**DIRECTORY, 'address': 'ipa01'}}),
            with_directory(extra={'directory': {**DIRECTORY, 'admin_password': 'x'}}),
            with_directory(extra={'directory': {k: v for k, v in DIRECTORY.items() if k != 'server'}}),
        ]
        no_gate = with_directory([{'name': 'tgrethel', 'directory': True, 'browser': True}])
        del no_gate['workstations'][0]['browser']['sign_in']
        no_dir = with_directory()
        del no_dir['workstations'][0]['directory']
        for data in bad + [no_gate, no_dir]:
            with self.assertRaises(ConfigError):
                load_dict(data)

    def test_guest_document_carries_the_otp_only_when_it_exists(self):
        cfg = load_dict(with_directory())
        os.environ.pop('WS_TEST_OTP', None)
        doc = guest_document(cfg.workstations[0], cfg.provisioning)
        self.assertIsNone(doc['directory']['otp'])
        self.assertEqual(doc['users'][0]['password'], None)
        os.environ['WS_TEST_OTP'] = 'Zk3pQ9xTn2'
        try:
            doc = guest_document(cfg.workstations[0], cfg.provisioning)
        finally:
            del os.environ['WS_TEST_OTP']
        self.assertEqual(doc['directory']['otp'], 'Zk3pQ9xTn2')
        self.assertEqual(doc['directory']['fqdn'], 'ws-games.ipa.home.arpa')


class DirectoryHelpers(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(dirlib.passwd_entry('root:x:0:0::/root:/bin/bash\ntg:x:1003:1003::/home/tg:/bin/bash\n', 'tg'), (1003, 1003))
        self.assertIsNone(dirlib.passwd_entry('root:x:0:0::/root:/bin/bash\n', 'tg'))
        self.assertEqual(dirlib.getent_ids('tg:*:1268400003:1268400003:T:/home/tg:/bin/bash\n'), (1268400003, 1268400003))
        self.assertIsNone(dirlib.getent_ids(''))

    def test_hosts_merge_is_idempotent(self):
        once = dirlib.merge_hosts('127.0.0.1 localhost\n', '10.96.0.10', 'ipa01.ipa.home.arpa')
        self.assertEqual(dirlib.merge_hosts(once, '10.96.0.10', 'ipa01.ipa.home.arpa'), once)
        self.assertEqual(once.count('ipa01'), 2 - 1 + 1)
        self.assertIn('10.96.0.10 ipa01.ipa.home.arpa ipa01', once)

    def test_resolved_dropin_only_for_the_zone(self):
        self.assertIn('Domains=~ipa.home.arpa', dirlib.resolved_dropin('ipa.home.arpa', '10.96.0.10'))


class GuestDirectory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'root'
        self.log = Path(self.tmp.name) / 'commands.log'

    def tearDown(self):
        self.tmp.cleanup()

    def provision(self, doc):
        env = dict(os.environ, WS_GUEST_ROOT=str(self.root), WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=str(self.log))
        return subprocess.run([sys.executable, str(PROVISION), 'apply'], input=json.dumps(doc), capture_output=True,
                              text=True, env=env)

    def argvs(self):
        return [json.loads(line)['argv'] for line in self.log.read_text().splitlines()]

    def doc(self, **over):
        users = [{'name': 'tgrethel', 'password': None, 'directory': True, 'console': True, 'browser': False},
                 {'name': 'ben', 'password': 'pw-ben-456', 'console': False, 'browser': True}]
        return document(**{'users': users, 'directory': dict(GUEST_DIR), **over})

    def test_validation(self):
        bad = [{'directory': {**GUEST_DIR, 'realm': 'x'}}, {'directory': {**GUEST_DIR, 'address': 'nope'}},
               {'directory': {**GUEST_DIR, 'fqdn': 'ws.other.example'}}, {'directory': {**GUEST_DIR, 'otp': 'a b'}},
               {'directory': None}]
        for extra in bad:
            self.assertEqual(self.provision(self.doc(**extra)).returncode, 2, extra)
        self.assertEqual(self.provision(document(users=[{'name': 'tg', 'password': 'x' * 8, 'directory': True}])).returncode, 2)

    def test_join_resolver_and_users(self):
        p = self.provision(self.doc())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        join = [c for c in cmds if c[0] == 'ipa-client-install']
        self.assertEqual(len(join), 1)
        self.assertEqual(join[0][join[0].index('--password') + 1], 'Zk3pQ9xTn2')
        for flag in ('--unattended', '--no-ntp', '--mkhomedir', '--hostname', 'ws-games.ipa.home.arpa'):
            self.assertIn(flag, join[0])
        self.assertIn(['hostnamectl', 'set-hostname', 'ws-games.ipa.home.arpa'], cmds)
        self.assertIn('Domains=~ipa.home.arpa', (self.root / 'etc/systemd/resolved.conf.d/50-workstation-directory.conf').read_text())
        self.assertIn('10.96.0.10 ipa01.ipa.home.arpa ipa01', (self.root / 'etc/hosts').read_text())
        # the Directory user is never created or given a password locally; the local user is
        self.assertFalse([c for c in cmds if c[0] == 'useradd' and c[-1] == 'tgrethel'])
        self.assertTrue([c for c in cmds if c[0] == 'useradd' and c[-1] == 'ben'])
        self.assertIn(['gpasswd', '-a', 'tgrethel', 'render'], cmds)
        self.assertIn(['gpasswd', '-a', 'tgrethel', 'input'], cmds)  # console holder
        chpasswd = [json.loads(line)['stdin'] for line in self.log.read_text().splitlines() if json.loads(line)['argv'] == ['chpasswd']]
        self.assertEqual(chpasswd, ['ben:pw-ben-456\n'])
        self.assertTrue(json.loads(p.stdout.strip().splitlines()[-1])['directory']['joined'])
        self.assertIn('freeipa-client', ' '.join(' '.join(c) for c in cmds if c[:2] == ['apt-get', 'install']))

    def test_enrolled_vm_needs_no_otp_and_does_not_join_again(self):
        (self.root / 'etc/ipa').mkdir(parents=True)
        (self.root / 'etc/ipa/default.conf').write_text('[global]\n')
        d = {**GUEST_DIR, 'otp': None}
        p = self.provision(self.doc(directory=d))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse([c for c in self.argvs() if c[0] == 'ipa-client-install'])

    def test_not_enrolled_without_otp_is_an_error_that_says_so(self):
        p = self.provision(self.doc(directory={**GUEST_DIR, 'otp': None}))
        self.assertEqual(p.returncode, 1)
        self.assertIn('directory.otp', p.stdout)
        self.assertNotIn('Zk3pQ9xTn2', p.stdout + p.stderr)

    def test_local_account_becomes_the_directory_account(self):
        (self.root / 'etc').mkdir(parents=True)
        (self.root / 'etc/passwd').write_text('root:x:0:0::/root:/bin/bash\ntgrethel:x:1003:1003::/home/tgrethel:/bin/bash\n')
        p = self.provision(self.doc())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cmds = self.argvs()
        self.assertIn(['userdel', 'tgrethel'], cmds)  # no -r: the home stays
        self.assertLess(cmds.index(['loginctl', 'terminate-user', 'tgrethel']), cmds.index(['userdel', 'tgrethel']))
        chown = [c for c in cmds if c[0] == 'find' and 'chown' in c]
        self.assertTrue(chown)
        self.assertEqual(chown[0][chown[0].index('-uid') + 1], '1003')
        self.assertIn('3000001:3000001', chown[0])
        self.assertLess(cmds.index(['userdel', 'tgrethel']), cmds.index(chown[0]))
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])['directory']['migrated']['tgrethel'],
                         {'from': [1003, 1003], 'to': [3000001, 3000001]})

    def test_nothing_to_migrate_when_there_is_no_local_account(self):
        p = self.provision(self.doc())
        self.assertNotIn('migrated', json.loads(p.stdout.strip().splitlines()[-1])['directory'])
        self.assertNotIn(['userdel', 'tgrethel'], self.argvs())

    def test_no_directory_no_change(self):
        p = self.provision(document())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse([c for c in self.argvs() if c[0] in ('ipa-client-install', 'hostnamectl')])
        self.assertNotIn('directory', json.loads(p.stdout.strip().splitlines()[-1]))


if __name__ == '__main__':
    unittest.main()

"""No secret given to restic may come back in its error text; a missing password is its own kind of error."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'reader'))

import run as runscript  # noqa: E402
from workstation import openbao  # noqa: E402
from workstation.config import ConfigError, OpenBao, SecretMissing  # noqa: E402

RCLONE = '[dav]\ntype = webdav\nuser = backup\npass = OBSCURED-dav-pass\ntoken = {"access_token":"TOKEN-abc","expiry":"x"}\n'
KEY = '-----BEGIN OPENSSH PRIVATE KEY-----\nKEYLINEKEYLINEKEYLINE\n-----END OPENSSH PRIVATE KEY-----\n'


class RunRedactsTest(unittest.TestCase):
    def answer(self, stderr):
        def fake(argv, env, **kw):
            return type('P', (), {'returncode': 1, 'stdout': '', 'stderr': stderr})()
        request = {'env': {'RESTIC_REPOSITORY': 'rest:https://backup.example/ws', 'RESTIC_PASSWORD': 'PW-repository',
                           'AWS_SECRET_ACCESS_KEY': 'AWS-secret', 'RCLONE_CONFIG': '{dir}/rclone.conf'},
                   'files': {'rclone.conf': RCLONE, 'ssh_key': KEY, 'known_hosts': 'backup.example ssh-ed25519 AAAA'},
                   'args': []}
        with tempfile.TemporaryDirectory() as tmp:
            return runscript.run(request, base=tmp, call=fake)['stderr']

    def test_every_secret_is_blanked(self):
        out = self.answer('a PW-repository b AWS-secret c OBSCURED-dav-pass d TOKEN-abc e KEYLINEKEYLINEKEYLINE '
                          'at rest:https://backup.example/ws')
        for secret in ('PW-repository', 'AWS-secret', 'OBSCURED-dav-pass', 'TOKEN-abc', 'KEYLINE'):
            self.assertNotIn(secret, out)
        self.assertIn('rest:https://backup.example/ws', out)

    def test_files_restic_could_not_read_are_listed_whatever_follows_them(self):
        lines = [json.dumps({'message_type': 'error', 'error': {'message': f'open PW-repository {i}'}, 'item': f'/ws/{i}'})
                 for i in range(30)]
        def fake(argv, env, **kw):
            return type('P', (), {'returncode': 3, 'stdout': '', 'stderr': '\n'.join([*lines, 'x' * 3000])})()
        request = {'env': {'RESTIC_PASSWORD': 'PW-repository'}, 'files': {}, 'args': []}
        with tempfile.TemporaryDirectory() as tmp:
            out = runscript.run(request, base=tmp, call=fake)
        self.assertEqual(out['unreadable_count'], 30)
        self.assertEqual(out['unreadable'], [f'/ws/{i}' for i in range(20)])

    def test_blanked_before_it_is_cut(self):
        out = self.answer('PW-repository' + 'x' * 1995)
        self.assertNotIn('ory', out)
        self.assertLessEqual(len(out), 2000)


class MissingSecretTest(unittest.TestCase):
    BAO = OpenBao('https://bao.example', None, 'AA', None, None, None)

    def read(self, call):
        with mock.patch.object(openbao, '_call', call), mock.patch.object(openbao, '_token', lambda bao: 't'):
            return openbao.read_secret(self.BAO, 'kv/a/b#password')

    def test_no_such_secret_and_no_such_field(self):
        def gone(*a, **kw):
            raise openbao.HttpError('text that may change', 404)
        with self.assertRaises(SecretMissing):
            self.read(gone)
        with self.assertRaises(SecretMissing):
            self.read(lambda *a, **kw: {'data': {'data': {'other': 'x'}}})

    def test_any_other_failure_is_not_missing(self):
        for code in (403, 500):
            def refused(*a, **kw):
                raise openbao.HttpError('HTTP 404 in the text is missing', code)
            with self.subTest(code), self.assertRaises(ConfigError) as caught:
                self.read(refused)
            self.assertNotIsInstance(caught.exception, SecretMissing)


if __name__ == '__main__':
    unittest.main()

import hashlib
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from fakepve import have_openssl  # noqa: E402
from workstation.config import ConfigError, OpenBao, SecretRef  # noqa: E402

TOKEN = 'hvs.test-token-value'  # the read role: read and list, as OpsTend's app access gives it
WRITER = 'hvs.test-writer-token'  # the writer role: create and update below apps/workstation/ only


class FakeBao:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        cert, key = d / 'cert.pem', d / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=bao',
                        '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest().upper()
        self.fingerprint = ':'.join(digest[i:i + 2] for i in range(0, 64, 2))
        self.requests = []
        self.kv = {'apps/workstation/tv': {'password': 's3cret-pw'}}  # KV v2 secrets of the mount "opstend"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.requests.append(('GET', self.path, self.headers.get('X-Vault-Token')))
                if self.headers.get('X-Vault-Token') != TOKEN:  # the writer role cannot read
                    return self.reply(403, {'errors': ['permission denied']})
                prefix = '/v1/opstend/data/'
                if self.path.startswith(prefix) and self.path[len(prefix):] in fake.kv:
                    return self.reply(200, {'data': {'data': fake.kv[self.path[len(prefix):]], 'metadata': {}}})
                self.reply(404, {'errors': []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fake.requests.append(('POST', self.path, body))
                if self.path == '/v1/auth/approle/login' and body == {'role_id': 'r1', 'secret_id': 's1'}:
                    return self.reply(200, {'auth': {'client_token': TOKEN}})
                if self.path == '/v1/auth/approle/login' and body == {'role_id': 'rw', 'secret_id': 'sw'}:
                    return self.reply(200, {'auth': {'client_token': WRITER}})
                if (self.path.startswith('/v1/opstend/data/apps/workstation/') and self.headers.get('X-Vault-Token') == WRITER
                        and '..' not in self.path):
                    fake.kv[self.path[len('/v1/opstend/data/'):]] = body['data']
                    return self.reply(200, {'data': {'version': 1}})
                if self.path.startswith('/v1/opstend/data/') or self.path.startswith('/v1/opstend/metadata/'):
                    return self.reply(403, {'errors': ['permission denied']})
                self.reply(400, {'errors': ['invalid']})

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # the certificate probe of a pinned fingerprint hangs up after the handshake
                if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ssl.SSLError)):
                    super().handle_error(request, client_address)

        self.server = Server(('127.0.0.1', 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'https://127.0.0.1:{self.server.server_address[1]}'
        self.dir = d

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()


@unittest.skipUnless(have_openssl(), 'openssl is needed for the fake OpenBao')
class OpenBaoTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBao()
        tok = self.fake.dir / 'token'
        tok.write_text(TOKEN + '\n')
        self.token = SecretRef('file', str(tok))

    def tearDown(self):
        self.fake.close()

    def bao(self, **kw):
        args = dict(url=self.fake.url, tls_ca=None, tls_fingerprint=self.fake.fingerprint, token=self.token,
                    role_id=None, secret_id=None)
        args.update(kw)
        return OpenBao(**args)

    def test_token_read(self):
        ref = SecretRef('openbao', 'opstend/apps/workstation/tv#password', self.bao())
        self.assertEqual(ref.resolve(), 's3cret-pw')
        self.assertEqual(self.fake.requests[-1][:2], ('GET', '/v1/opstend/data/apps/workstation/tv'))

    def test_approle_login(self):
        role = self.fake.dir / 'role'
        role.write_text('r1')
        sec = self.fake.dir / 'sec'
        sec.write_text('s1')
        bao = self.bao(token=None, role_id=SecretRef('file', str(role)), secret_id=SecretRef('file', str(sec)))
        self.assertEqual(SecretRef('openbao', 'opstend/apps/workstation/tv#password', bao).resolve(), 's3cret-pw')

    def test_missing_field_and_path(self):
        with self.assertRaises(ConfigError) as ctx:
            SecretRef('openbao', 'opstend/apps/workstation/tv#user', self.bao()).resolve()
        self.assertNotIn('s3cret', str(ctx.exception))
        with self.assertRaises(ConfigError):
            SecretRef('openbao', 'opstend/apps/nothing#password', self.bao()).resolve()

    def test_pinned_certificate_mismatch_sends_nothing(self):
        with self.assertRaises(ConfigError):
            SecretRef('openbao', 'opstend/apps/workstation/tv#password', self.bao(tls_fingerprint='AA:' * 31 + 'AA')).resolve()
        self.assertEqual(self.fake.requests, [])


if __name__ == '__main__':
    unittest.main()

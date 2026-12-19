"""A small HTTPS fake of the Proxmox VE API for tests."""
from __future__ import annotations

import hashlib
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def have_openssl() -> bool:
    return shutil.which('openssl') is not None


class FakePve:
    """Records requests; serves a tiny in-memory VM table."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.cert, self.key = d / 'cert.pem', d / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=fakepve',
                        '-keyout', str(self.key), '-out', str(self.cert)], check=True, capture_output=True)
        der = ssl.PEM_cert_to_DER_cert(self.cert.read_text())
        digest = hashlib.sha256(der).hexdigest().upper()
        self.fingerprint = ':'.join(digest[i:i + 2] for i in range(0, 64, 2))
        self.requests: list[dict] = []
        self.vms: dict[int, dict] = {}
        self.task_status: dict[str, dict] = {}
        self.fail_paths: dict[str, tuple[int, str]] = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def _reply(self, code: int, data) -> None:
                body = json.dumps({'data': data}).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length).decode() if length else ''
                parsed = urllib.parse.urlsplit(self.path)
                form = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
                query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
                fake.requests.append({'method': method, 'path': parsed.path, 'form': form, 'query': query,
                                      'raw': raw, 'auth': self.headers.get('Authorization')})
                if parsed.path in fake.fail_paths:
                    code, msg = fake.fail_paths[parsed.path]
                    self.send_response(code, msg)
                    self.end_headers()
                    return
                code, data = fake.route(method, parsed.path, form, query)
                self._reply(code, data)

            def do_GET(self):
                self._handle('GET')

            def do_POST(self):
                self._handle('POST')

            def do_PUT(self):
                self._handle('PUT')

            def do_DELETE(self):
                self._handle('DELETE')

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):  # probes that close early are normal
                pass

        self.server = Server(('127.0.0.1', 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(self.cert), str(self.key))
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.url = f'https://127.0.0.1:{self.server.server_address[1]}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._upid = 0

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _task(self, ok: bool = True) -> str:
        self._upid += 1
        upid = f'UPID:pve1:{self._upid:08X}:task'
        self.task_status[upid] = {'status': 'stopped', 'exitstatus': 'OK' if ok else 'command failed'}
        return upid

    def route(self, method: str, path: str, form: dict, query: dict):
        parts = path.strip('/').split('/')
        # /api2/json/nodes/{node}/...
        if parts[:3] != ['api2', 'json', 'nodes']:
            return 404, None
        rest = parts[4:]
        if rest[:1] == ['tasks'] and rest[2:] == ['status']:
            upid = urllib.parse.unquote(rest[1])
            return 200, self.task_status.get(upid, {'status': 'running'})
        if rest == ['qemu'] and method == 'POST':
            vmid = int(form['vmid'])
            self.vms[vmid] = {'status': 'stopped', 'config': dict(form)}
            return 200, self._task()
        if rest[:1] == ['qemu'] and len(rest) >= 2:
            vmid = int(rest[1])
            vm = self.vms.get(vmid)
            if vm is None:
                return 500, None
            tail = rest[2:]
            if tail == ['status', 'current']:
                return 200, {'status': vm['status'], 'vmid': vmid, 'name': vm['config'].get('name')}
            if tail == ['config'] and method == 'GET':
                return 200, vm['config']
            if tail == ['config'] and method in ('POST', 'PUT'):
                vm['config'].update(form)
                return 200, self._task() if method == 'POST' else None
            if tail == ['resize']:
                vm['config']['resized'] = form.get('size')
                return 200, self._task()
            if tail == ['move_disk']:
                target = self.vms.get(int(form['target-vmid']))
                if target is None:
                    return 500, None
                target['config'][form['target-disk']] = vm['config'].pop(form['disk'])
                return 200, self._task()
            if tail == ['status', 'start']:
                vm['status'] = 'running'
                return 200, self._task()
            if tail in (['status', 'shutdown'], ['status', 'stop']):
                vm['status'] = 'stopped'
                return 200, self._task()
            if tail == [] and method == 'DELETE':
                del self.vms[vmid]
                return 200, self._task()
        return 404, None

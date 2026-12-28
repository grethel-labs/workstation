"""Read one field of a KV version 2 secret from OpenBao (or Vault) at run time.

TLS is always verified: against a CA file, or against a pinned certificate fingerprint
(checked before anything is sent). Values are returned to the caller only; errors name
the reference, never a value.
"""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from .config import ConfigError, OpenBao, SecretMissing
from .proxmox import _fingerprint

_TOKENS: dict[int, str] = {}  # AppRole tokens per configuration, for this process only


class HttpError(ConfigError):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def _context(bao: OpenBao) -> ssl.SSLContext:
    if bao.tls_ca:
        return ssl.create_default_context(cafile=bao.tls_ca)
    parsed = urllib.parse.urlsplit(bao.url)
    try:
        pem = ssl.get_server_certificate((parsed.hostname, parsed.port or 8200), timeout=15)
    except OSError as exc:
        raise ConfigError(f'cannot reach OpenBao at {bao.url}: {exc}') from None
    seen = _fingerprint(ssl.PEM_cert_to_DER_cert(pem))
    if seen != bao.tls_fingerprint:
        raise ConfigError(f'OpenBao at {bao.url} has certificate {seen}, expected {bao.tls_fingerprint}; nothing was sent')
    ctx = ssl.create_default_context(cadata=pem)
    ctx.check_hostname = False  # replaced by the fingerprint check above
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return ctx


def _call(bao: OpenBao, method: str, path: str, token: str | None = None, body: dict | None = None) -> dict:
    req = urllib.request.Request(f'{bao.url}/v1/{path}', method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if token is not None:
        req.add_header('X-Vault-Token', token)
    if body is not None:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, context=_context(bao), timeout=15) as resp:  # noqa: S310 (configured https URL)
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        raise HttpError(f'OpenBao {method} {path.split("?")[0]}: HTTP {exc.code}', exc.code) from None
    except (urllib.error.URLError, socket.timeout, ssl.SSLError, ConnectionError, ValueError) as exc:
        raise ConfigError(f'OpenBao {method} {path.split("?")[0]}: {getattr(exc, "reason", exc)}') from None


def _token(bao: OpenBao) -> str:
    if bao.token is not None:
        return bao.token.resolve()
    key = id(bao)
    if key not in _TOKENS:
        auth = _call(bao, 'POST', 'auth/approle/login',
                     body={'role_id': bao.role_id.resolve(), 'secret_id': bao.secret_id.resolve()}).get('auth') or {}
        if not auth.get('client_token'):
            raise ConfigError('OpenBao AppRole login gave no token')
        _TOKENS[key] = auth['client_token']
    return _TOKENS[key]


def _writer_token(bao: OpenBao) -> str:
    """Token of the writer role (OpsTend's app access, write permission on); only writing uses it."""
    if bao.writer_role_id is None or bao.writer_secret_id is None:
        raise ConfigError('OpenBao: no writer role configured. Switch on the write permission in the app access of '
                          'OpsTend and put the writer role under openbao.writer.approle')
    key = -id(bao)
    if key not in _TOKENS:
        auth = _call(bao, 'POST', 'auth/approle/login',
                     body={'role_id': bao.writer_role_id.resolve(), 'secret_id': bao.writer_secret_id.resolve()}).get('auth') or {}
        if not auth.get('client_token'):
            raise ConfigError('OpenBao writer login gave no token')
        _TOKENS[key] = auth['client_token']
    return _TOKENS[key]


def read_secret(bao: OpenBao | None, ref: str) -> str:
    """Return FIELD of the KV v2 secret MOUNT/PATH, for a reference MOUNT/PATH#FIELD."""
    if bao is None:
        raise ConfigError(f'secret <secret openbao:{ref}>: no openbao section')
    location, _, field = ref.partition('#')
    mount, _, path = location.partition('/')
    try:
        data = _call(bao, 'GET', f'{urllib.parse.quote(mount)}/data/{urllib.parse.quote(path)}', token=_token(bao))
    except HttpError as exc:
        if exc.code != 404:
            raise
        raise SecretMissing(str(exc)) from None
    values = (data.get('data') or {}).get('data') or {}
    if not isinstance(values.get(field), str):
        raise SecretMissing(f'secret <secret openbao:{ref}>: field {field} is missing')
    return values[field]


def write_secret_field(bao: OpenBao | None, ref: str, value: str) -> None:
    """Set FIELD of the KV v2 secret MOUNT/PATH and keep its other fields (KV v2 writes replace the whole secret).

    The old fields are read with the read role; the write goes through the writer role, which can only write."""
    if bao is None:
        raise ConfigError(f'secret <secret openbao:{ref}>: no openbao section')
    _writer_token(bao)  # fail with the clear message before anything is read
    location, _, field = ref.partition('#')
    mount, _, path = location.partition('/')
    url = f'{urllib.parse.quote(mount)}/data/{urllib.parse.quote(path)}'
    try:
        current = (_call(bao, 'GET', url, token=_token(bao)).get('data') or {}).get('data') or {}
    except HttpError as exc:
        if exc.code != 404:
            raise
        current = {}
    _call(bao, 'POST', url, token=_writer_token(bao), body={'data': {**current, field: value}})

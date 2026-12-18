"""Read the list of OpsTend's web apps (its publications) for the bookmark folder "OpsTend Apps".

Runs on the host that runs this service, never in a guest: the sign-in used here stays out of every
VM. TLS is checked against a pinned certificate fingerprint before anything is sent.
"""
from __future__ import annotations

import http.cookiejar
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from .config import BookmarkSource, ConfigError
from .proxmox import _fingerprint

MAX_ENTRIES = 200


def _opener(src: BookmarkSource) -> urllib.request.OpenerDirector:
    parsed = urllib.parse.urlsplit(src.url)
    try:
        pem = ssl.get_server_certificate((parsed.hostname, parsed.port or 443), timeout=15)
    except OSError as exc:
        raise ConfigError(f'cannot reach {src.url}: {exc}') from None
    seen = _fingerprint(ssl.PEM_cert_to_DER_cert(pem))
    if seen != src.tls_fingerprint:
        raise ConfigError(f'{src.url} has certificate {seen}, expected {src.tls_fingerprint}; nothing was sent')
    ctx = ssl.create_default_context(cadata=pem)
    ctx.check_hostname = False  # replaced by the fingerprint check above
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), urllib.request.HTTPCookieProcessor(jar))


def _call(opener, src: BookmarkSource, method: str, path: str, body: dict | None = None, csrf: str | None = None):
    req = urllib.request.Request(f'{src.url}{path}', method=method, data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header('Content-Type', 'application/json')
    if csrf:
        req.add_header('X-CSRF-Token', csrf)
    try:
        with opener.open(req, timeout=30) as resp:  # noqa: S310 (configured https URL, certificate pinned)
            return json.loads(resp.read() or b'null')
    except urllib.error.HTTPError as exc:
        raise ConfigError(f'OpsTend {method} {path}: HTTP {exc.code}') from None
    except (urllib.error.URLError, socket.timeout, ssl.SSLError, ConnectionError, ValueError) as exc:
        raise ConfigError(f'OpsTend {method} {path}: {getattr(exc, "reason", exc)}') from None


def apps_list(src: BookmarkSource) -> list[dict]:
    """[{name, url}] for every publication that is live and speaks http(s); sorted by name."""
    opener = _opener(src)
    session = _call(opener, src, 'GET', '/api/session') or {}
    _call(opener, src, 'POST', '/api/session', {'username': src.username, 'password': src.password.resolve()}, session.get('csrf'))
    csrf = (_call(opener, src, 'GET', '/api/session') or {}).get('csrf')
    pubs = _call(opener, src, 'GET', '/api/publications', csrf=csrf) or []
    out, seen = [], set()
    for pub in pubs if isinstance(pubs, list) else []:
        url = pub.get('url') if isinstance(pub, dict) else None
        if not isinstance(url, str) or pub.get('state') != 'live' or pub.get('protocol', 'http') not in ('http', 'https') \
                or not url.startswith(('http://', 'https://')) or url in seen:
            continue
        seen.add(url)
        title = str(pub.get('workload_name') or '')
        name = (title if title and ':' not in title else str(pub.get('hostname') or url))[:80]  # not an internal id like host-linux:x
        out.append({'name': name, 'url': url})
    return sorted(out, key=lambda e: (e['name'].lower(), e['url']))[:MAX_ENTRIES]

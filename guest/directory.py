"""Directory (FreeIPA) membership of a workstation: validation and pure helpers, no side effects."""
from __future__ import annotations

import ipaddress
import re

REALM_RE = re.compile(r'^[A-Z][A-Z0-9.-]{1,62}$')
HOST_RE = re.compile(r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?){1,6}$')
DOMAIN_RE = HOST_RE
OTP_RE = re.compile(r'^[A-Za-z0-9+/=_.-]{6,128}$')
RESOLVED_DROPIN = '/etc/systemd/resolved.conf.d/50-workstation-directory.conf'


class Invalid(ValueError):
    pass


def validate(doc: dict) -> None:
    """Check doc['directory'] (None, or realm/domain/server/address/fqdn/otp) and the users that come from it."""
    d = doc.setdefault('directory', None)
    users = doc['users']
    wanted = [u for u in users if u.get('directory')]
    if d is None:
        if wanted:
            raise Invalid('users from the Directory need the directory section')
        return
    if not isinstance(d, dict) or not REALM_RE.fullmatch(str(d.get('realm', ''))):
        raise Invalid('directory.realm: expected a Kerberos realm such as IPA.HOME.ARPA')
    for key in ('domain', 'server', 'fqdn'):
        if not HOST_RE.fullmatch(str(d.get(key, ''))):
            raise Invalid(f'directory.{key}: expected a host name')
    try:
        ipaddress.ip_address(d.get('address'))
    except ValueError:
        raise Invalid('directory.address: expected an IP address') from None
    if not str(d['fqdn']).endswith('.' + d['domain']):
        raise Invalid('directory.fqdn: must lie in the directory domain')
    otp = d.setdefault('otp', None)
    if otp is not None and not OTP_RE.fullmatch(str(otp)):
        raise Invalid('directory.otp: not a one-time password')
    for u in users:
        if u.get('directory') and u.get('password') is not None:
            raise Invalid(f'{u["name"]}: a Directory user has no local password')


def resolved_dropin(domain: str, address: str) -> str:
    """Ask the Directory's DNS for the Directory's own zone only."""
    return f'# written by the workstation service\n[Resolve]\nDNS={address}\nDomains=~{domain}\n'


def hosts_line(address: str, server: str) -> str:
    return f'{address} {server} {server.split(".")[0]}  # workstation: Directory server'


def merge_hosts(text: str, address: str, server: str) -> str:
    keep = [ln for ln in text.splitlines() if not ln.rstrip().endswith('# workstation: Directory server')]
    return '\n'.join(keep + [hosts_line(address, server)]) + '\n'


def passwd_entry(text: str, name: str) -> tuple[int, int] | None:
    """(uid, gid) of a local /etc/passwd entry, None when the file has none."""
    for line in text.splitlines():
        f = line.split(':')
        if len(f) >= 4 and f[0] == name and f[2].isdigit() and f[3].isdigit():
            return int(f[2]), int(f[3])
    return None


def getent_ids(out: str) -> tuple[int, int] | None:
    f = out.strip().split(':')
    return (int(f[2]), int(f[3])) if len(f) >= 4 and f[2].isdigit() and f[3].isdigit() else None

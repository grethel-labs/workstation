"""Load and validate the workstation configuration.

Secrets are only references (``env:NAME`` or ``file:/path``) and are resolved when an
operation needs them, never while loading.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r'^[a-z][a-z0-9-]{1,30}$')
USER_RE = re.compile(r'^[a-z_][a-z0-9_-]{0,30}$')
CONNECTOR_RE = re.compile(r'^(HDMI-A|DP|eDP|DVI-D)-[0-9]{1,2}$')
RESOLUTION_RE = re.compile(r'^[0-9]{3,4}x[0-9]{3,4}$')
FINGERPRINT_RE = re.compile(r'^([0-9A-Fa-f]{2}:){31}[0-9A-Fa-f]{2}$')
HOSTNAME_RE = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')
ENV_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,127}$')
STORAGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}$')
BRIDGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,15}$')
IMAGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}:import/[A-Za-z0-9_.+-]{1,200}$')
SSH_PUB_RE = re.compile(r'^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{20,1024}( [^\n\r]{0,200})?$')
KNOWN_HOST_RE = re.compile(r'^[^\s]{1,255} (ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{20,1024}$')
TOKEN_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}@[A-Za-z0-9._-]{1,64}![A-Za-z][A-Za-z0-9._-]{0,63}$')
PROFILES = ('virgl', 'venus')


class ConfigError(ValueError):
    """The configuration is invalid or a secret reference cannot be resolved."""


@dataclass(frozen=True)
class SecretRef:
    kind: str
    value: str

    def __str__(self) -> str:
        return f'<secret {self.kind}:{self.value}>'

    __repr__ = __str__

    def resolve(self) -> str:
        if self.kind == 'env':
            if self.value not in os.environ:
                raise ConfigError(f'secret {self}: environment variable is not set')
            return os.environ[self.value]
        try:
            text = Path(self.value).read_text(encoding='utf-8')
        except OSError as exc:
            raise ConfigError(f'secret {self}: cannot read file ({exc.strerror})') from None
        return text[:-1] if text.endswith('\n') else text


@dataclass(frozen=True)
class User:
    name: str
    password: SecretRef
    console: bool
    browser: bool


@dataclass(frozen=True)
class Network:
    ip: str
    gateway: str
    dns: list[str]


@dataclass(frozen=True)
class Gpu:
    profile: str
    hostmem_mib: int


@dataclass(frozen=True)
class Access:
    enabled: bool
    allowed_networks: list[str]
    tls_cert: SecretRef | None = None
    tls_key: SecretRef | None = None


@dataclass(frozen=True)
class Workstation:
    name: str
    vmid: int
    cores: int
    memory_mib: int
    disk_gib: int
    network: Network
    gpu: Gpu
    screens: int
    users: list[User]
    browser: Access
    stream: Access

    @property
    def address(self) -> str:
        return self.network.ip.split('/')[0]


@dataclass(frozen=True)
class HostChannel:
    address: str
    key: SecretRef
    known_host: str


@dataclass(frozen=True)
class Proxmox:
    url: str
    node: str
    token_id: str
    token_secret: SecretRef
    tls_fingerprint: str | None
    tls_ca: str | None
    host_channel: HostChannel | None


@dataclass(frozen=True)
class Provisioning:
    ssh_key: SecretRef
    ssh_public_key: str
    source_network: str


@dataclass(frozen=True)
class Defaults:
    storage: str
    bridge: str
    image: str


@dataclass(frozen=True)
class HostDisplay:
    workstation: str
    connectors: list[str]
    resolution: str
    fps: int


@dataclass(frozen=True)
class Config:
    environment: str
    proxmox: Proxmox
    provisioning: Provisioning
    defaults: Defaults
    workstations: list[Workstation]
    host_display: HostDisplay | None
    gtt_margin_mib: int = 4096
    mem_margin_mib: int = 4096
    path: str = field(default='', compare=False)

    def workstation(self, name: str) -> Workstation:
        for ws in self.workstations:
            if ws.name == name:
                return ws
        raise KeyError(name)


# --- helpers -------------------------------------------------------------------------

def _obj(value: Any, where: str, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f'{where}: expected an object')
    missing = required - value.keys()
    if missing:
        raise ConfigError(f'{where}: missing {", ".join(sorted(missing))}')
    unknown = value.keys() - required - set(optional)
    if unknown:
        raise ConfigError(f'{where}: unknown key {", ".join(sorted(unknown))}')
    return value


def _str(value: Any, where: str, pattern: re.Pattern | None = None) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f'{where}: expected a non-empty string')
    if pattern is not None and not pattern.fullmatch(value):
        raise ConfigError(f'{where}: invalid value')
    return value


def _int(value: Any, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f'{where}: expected a whole number from {low} to {high}')
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f'{where}: expected true or false')
    return value


def _secret(value: Any, where: str) -> SecretRef:
    ref = _str(_obj(value, where, {'ref'})['ref'], f'{where}.ref')
    kind, _, rest = ref.partition(':')
    if kind == 'env' and ENV_RE.fullmatch(rest):
        return SecretRef('env', rest)
    if kind == 'file' and rest.startswith('/') and '\n' not in rest:
        return SecretRef('file', rest)
    raise ConfigError(f'{where}.ref: expected env:NAME or file:/absolute/path')


def _cidr(value: Any, where: str) -> str:
    try:
        return str(ipaddress.ip_network(_str(value, where), strict=True))
    except ValueError:
        raise ConfigError(f'{where}: invalid network') from None


def _addr(value: Any, where: str) -> str:
    try:
        return str(ipaddress.ip_address(_str(value, where)))
    except ValueError:
        raise ConfigError(f'{where}: invalid address') from None


def _host(value: Any, where: str) -> str:
    text = _str(value, where)
    try:
        ipaddress.ip_address(text)
        return text
    except ValueError:
        return _str(text, where, HOSTNAME_RE)


def _list(value: Any, where: str, low: int = 0, high: int = 64) -> list:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ConfigError(f'{where}: expected a list of {low} to {high} entries')
    return value


# --- sections ------------------------------------------------------------------------

def _proxmox(value: Any) -> Proxmox:
    d = _obj(value, 'proxmox', {'url', 'node', 'token_id', 'token_secret'},
             {'tls_fingerprint', 'tls_ca', 'host_channel'})
    url = _str(d['url'], 'proxmox.url')
    m = re.fullmatch(r'https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?/?', url)
    if not m:
        raise ConfigError('proxmox.url: expected https://host[:port]')
    fingerprint = d.get('tls_fingerprint')
    ca = d.get('tls_ca')
    if fingerprint is None and ca is None:
        raise ConfigError('proxmox: set tls_fingerprint or tls_ca; TLS is always verified')
    if fingerprint is not None:
        fingerprint = _str(fingerprint, 'proxmox.tls_fingerprint', FINGERPRINT_RE).upper()
    if ca is not None:
        ca = _str(ca, 'proxmox.tls_ca')
        if not ca.startswith('/'):
            raise ConfigError('proxmox.tls_ca: expected an absolute path')
    channel = None
    if d.get('host_channel') is not None:
        h = _obj(d['host_channel'], 'proxmox.host_channel', {'address', 'key', 'known_host'})
        channel = HostChannel(
            address=_host(h['address'], 'proxmox.host_channel.address'),
            key=_secret(h['key'], 'proxmox.host_channel.key'),
            known_host=_str(h['known_host'], 'proxmox.host_channel.known_host', KNOWN_HOST_RE),
        )
    return Proxmox(
        url=url.rstrip('/'),
        node=_str(d['node'], 'proxmox.node', NAME_RE),
        token_id=_str(d['token_id'], 'proxmox.token_id', TOKEN_ID_RE),
        token_secret=_secret(d['token_secret'], 'proxmox.token_secret'),
        tls_fingerprint=fingerprint,
        tls_ca=ca,
        host_channel=channel,
    )


def _access(value: Any, where: str, tls: bool) -> Access:
    optional = {'allowed_networks', 'tls_cert', 'tls_key'} if tls else {'allowed_networks'}
    d = _obj(value, where, {'enabled'}, optional)
    enabled = _bool(d['enabled'], f'{where}.enabled')
    nets = [_cidr(n, f'{where}.allowed_networks') for n in _list(d.get('allowed_networks', []), f'{where}.allowed_networks')]
    if enabled and not nets:
        raise ConfigError(f'{where}.allowed_networks: name at least one network when enabled')
    cert = _secret(d['tls_cert'], f'{where}.tls_cert') if 'tls_cert' in d else None
    key = _secret(d['tls_key'], f'{where}.tls_key') if 'tls_key' in d else None
    if (cert is None) != (key is None):
        raise ConfigError(f'{where}: tls_cert and tls_key go together')
    return Access(enabled, nets, cert, key)


def _workstation(value: Any, i: int) -> Workstation:
    w = f'workstations[{i}]'
    d = _obj(value, w, {'name', 'vmid', 'cores', 'memory_mib', 'disk_gib', 'network', 'gpu', 'users', 'browser', 'stream'},
             {'screens'})
    net = _obj(d['network'], f'{w}.network', {'ip', 'gateway'}, {'dns'})
    try:
        iface = ipaddress.ip_interface(_str(net['ip'], f'{w}.network.ip'))
    except ValueError:
        raise ConfigError(f'{w}.network.ip: expected address/prefix') from None
    if '/' not in net['ip']:
        raise ConfigError(f'{w}.network.ip: expected address/prefix')
    network = Network(str(iface), _addr(net['gateway'], f'{w}.network.gateway'),
                      [_addr(a, f'{w}.network.dns') for a in _list(net.get('dns', []), f'{w}.network.dns', 0, 3)])
    g = _obj(d['gpu'], f'{w}.gpu', {'profile'}, {'hostmem_mib'})
    profile = _str(g['profile'], f'{w}.gpu.profile')
    if profile not in PROFILES:
        raise ConfigError(f'{w}.gpu.profile: expected one of {", ".join(PROFILES)}')
    hostmem = _int(g.get('hostmem_mib', 4096), f'{w}.gpu.hostmem_mib', 512, 32768) if profile == 'venus' else 0
    users = []
    for j, u in enumerate(_list(d['users'], f'{w}.users', 1, 16)):
        uw = f'{w}.users[{j}]'
        u = _obj(u, uw, {'name', 'password'}, {'console', 'browser'})
        console = _bool(u.get('console', False), f'{uw}.console')
        browser = _bool(u.get('browser', not console), f'{uw}.browser')
        users.append(User(_str(u['name'], f'{uw}.name', USER_RE), _secret(u['password'], f'{uw}.password'), console, browser))
    if len({u.name for u in users}) != len(users):
        raise ConfigError(f'{w}.users: names must be unique')
    if sum(u.console for u in users) > 1:
        raise ConfigError(f'{w}.users: at most one user may have console: true')
    if users[0].name == 'wsadmin' or any(u.name in ('root', 'wsadmin') for u in users):
        raise ConfigError(f'{w}.users: root and wsadmin are reserved')
    stream = _access(d['stream'], f'{w}.stream', tls=False)
    screens = _int(d.get('screens', 1), f'{w}.screens', 1, 4)
    if screens > 1 and not stream.enabled:
        raise ConfigError(f'{w}.screens: several screens need stream enabled')
    if screens > 1:
        # Lab spike 2026-12-12: the extra virtio head comes up disconnected and Sunshine
        # streams one head, so a second console screen would show nothing anywhere.
        raise ConfigError(f'{w}.screens: several GPU console screens are not supported yet; '
                          f'for several screens open more browser windows in a KasmVNC session')
    return Workstation(
        name=_str(d['name'], f'{w}.name', NAME_RE),
        vmid=_int(d['vmid'], f'{w}.vmid', 100, 999999999),
        cores=_int(d['cores'], f'{w}.cores', 1, 128),
        memory_mib=_int(d['memory_mib'], f'{w}.memory_mib', 2048, 1048576),
        disk_gib=_int(d['disk_gib'], f'{w}.disk_gib', 16, 65536),
        network=network,
        gpu=Gpu(profile, hostmem),
        screens=screens,
        users=users,
        browser=_access(d['browser'], f'{w}.browser', tls=True),
        stream=stream,
    )


def parse_config(data: Any, path: str = '') -> Config:
    d = _obj(data, 'configuration', {'service', 'environment', 'proxmox', 'provisioning', 'defaults', 'workstations'},
             {'host_display', 'gtt_margin_mib', 'mem_margin_mib'})
    if d['service'] != 'workstation':
        raise ConfigError('service: expected "workstation"')
    proxmox = _proxmox(d['proxmox'])
    p = _obj(d['provisioning'], 'provisioning', {'ssh_key', 'ssh_public_key', 'source_network'})
    prov = Provisioning(_secret(p['ssh_key'], 'provisioning.ssh_key'),
                        _str(p['ssh_public_key'], 'provisioning.ssh_public_key', SSH_PUB_RE),
                        _cidr(p['source_network'], 'provisioning.source_network'))
    df = _obj(d['defaults'], 'defaults', {'storage', 'bridge', 'image'})
    defaults = Defaults(_str(df['storage'], 'defaults.storage', STORAGE_RE),
                        _str(df['bridge'], 'defaults.bridge', BRIDGE_RE),
                        _str(df['image'], 'defaults.image', IMAGE_RE))
    workstations = [_workstation(w, i) for i, w in enumerate(_list(d['workstations'], 'workstations', 1, 64))]
    for attr in ('name', 'vmid'):
        values = [getattr(w, attr) for w in workstations]
        if len(set(values)) != len(values):
            raise ConfigError(f'workstations: {attr} must be unique')
    if proxmox.host_channel is None and any(w.gpu.profile == 'venus' for w in workstations):
        raise ConfigError('proxmox.host_channel: required for gpu profile venus (Proxmox lets only root set it)')
    display = None
    if d.get('host_display') is not None:
        h = _obj(d['host_display'], 'host_display', {'workstation', 'connectors'}, {'resolution', 'fps'})
        if proxmox.host_channel is None:
            raise ConfigError('host_display: needs proxmox.host_channel')
        name = _str(h['workstation'], 'host_display.workstation')
        target = next((w for w in workstations if w.name == name), None)
        if target is None:
            raise ConfigError('host_display.workstation: not one of the configured workstations')
        if not target.stream.enabled:
            raise ConfigError('host_display.workstation: needs stream enabled on that workstation')
        connectors = [_str(c, 'host_display.connectors', CONNECTOR_RE) for c in _list(h['connectors'], 'host_display.connectors', 1, 4)]
        if len(set(connectors)) != len(connectors):
            raise ConfigError('host_display.connectors: must be unique')
        display = HostDisplay(name, connectors,
                              _str(h.get('resolution', '1920x1080'), 'host_display.resolution', RESOLUTION_RE),
                              _int(h.get('fps', 60), 'host_display.fps', 30, 144))
    return Config(
        environment=_str(d['environment'], 'environment', NAME_RE),
        proxmox=proxmox,
        provisioning=prov,
        defaults=defaults,
        workstations=workstations,
        host_display=display,
        gtt_margin_mib=_int(d.get('gtt_margin_mib', 4096), 'gtt_margin_mib', 0, 65536),
        mem_margin_mib=_int(d.get('mem_margin_mib', 4096), 'mem_margin_mib', 0, 65536),
        path=path,
    )


def load_config(path: str | Path) -> Config:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except OSError as exc:
        raise ConfigError(f'cannot read configuration: {exc.strerror}') from None
    except (ValueError, UnicodeError) as exc:
        raise ConfigError(f'configuration is not valid JSON: {exc}') from None
    return parse_config(data, str(path))

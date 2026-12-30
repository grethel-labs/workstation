"""Load and validate the workstation configuration.

Secrets are only references (``env:NAME`` or ``file:/path``) and are resolved when an
operation needs them, never while loading.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import sys
import urllib.parse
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
IFACE_NAME_RE = re.compile(r'^[a-z][a-z0-9-]{0,14}$')
MAC_RE = re.compile(r'^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$')
MAX_ROUTES = 64
MAX_INTERFACES = 8
IMAGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,63}:import/[A-Za-z0-9_.+-]{1,200}$')
SSH_PUB_RE = re.compile(r'^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{20,1024}( [^\n\r]{0,200})?$')
KNOWN_HOST_RE = re.compile(r'^[^\s]{1,255} (ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{20,1024}$')
TOKEN_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}@[A-Za-z0-9._-]{1,64}![A-Za-z][A-Za-z0-9._-]{0,63}$')
PROFILES = ('virgl', 'venus')
SESSIONS = ('desktop', 'tv')
BUNDLES = ('dev', 'creative', 'gaming', 'tv')
TV_APPS = ('jellyfin', 'youtube', 'netflix', 'prime-video', 'crunchyroll', 'spotify', 'dolphin')
# Data volumes: name -> (disk slot, serial the guest finds the disk by, mount point). The slots are fixed so a
# recreated VM gets each volume back in the same place.
VOLUMES = {'home': ('scsi1', 'WSHOME', '/home'), 'workspace': ('scsi2', 'WSWORKSPACE', '/workspace'),
           'library': ('scsi3', 'WSLIBRARY', '/library')}
WORKSPACE_GROUP_RE = re.compile(r'^[a-z][a-z0-9_-]{0,30}$')
PROJECT_URL_RE = re.compile(r'^https://[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?(/[A-Za-z0-9._~%+-]+){1,8}/?$')
PROJECT_PATH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}(/[A-Za-z0-9][A-Za-z0-9._-]{0,63}){0,3}$')
HOLDER_OFFSET = 100000  # the config-only VM that keeps a destroyed workstation's volumes
USB_ID_RE = re.compile(r'^[0-9a-f]{4}:[0-9a-f]{4}$')
TIMEZONE_RE = re.compile(r'^(UTC|[A-Z][A-Za-z_-]{1,30}(/[A-Z][A-Za-z0-9_+-]{1,30}){1,2})$')
OPENBAO_REF_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_.-]{1,128}){1,8}#[A-Za-z0-9_.-]{1,64}$')
DISPLAY_MODES = ('stream', 'direct')
ENCODER_PRESETS = ('ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium')
EDGE_SIDES = ('top', 'right', 'bottom', 'left')
EDGE_DIRECTIONS = ('left_to_right', 'right_to_left', 'top_to_bottom', 'bottom_to_top')
# The owner's TV strip (240 LEDs, from the lower left corner clockwise, gap in the bottom middle).
DEFAULT_EDGES = [
    {'side': 'bottom', 'count': 36, 'direction': 'right_to_left'},
    {'side': 'left', 'count': 43, 'direction': 'bottom_to_top'},
    {'side': 'top', 'count': 79, 'direction': 'left_to_right'},
    {'side': 'right', 'count': 43, 'direction': 'top_to_bottom'},
    {'side': 'bottom', 'count': 39, 'direction': 'right_to_left'},
]
THEMES_PATH = Path(__file__).resolve().parents[1] / 'guest' / 'themes' / '__init__.py'
PALETTE_PATH = Path(__file__).resolve().parents[1] / 'guest' / 'moods.json'
APPS_PATH = Path(__file__).resolve().parents[1] / 'guest' / 'apps.py'
SOURCE_RE = re.compile(r'^[a-z][a-z0-9-]{1,40}$')


def guest_apps():
    """The guest's app catalog and validation (guest/apps.py), loaded as a module of its own."""
    spec = importlib.util.spec_from_file_location('ws_guest_apps', APPS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def guest_themes():
    """The guest's desktop themes and their validation (guest/themes), loaded as a package of its own."""
    spec = importlib.util.spec_from_file_location('ws_guest_themes', THEMES_PATH, submodule_search_locations=[str(THEMES_PATH.parent)])
    module = importlib.util.module_from_spec(spec)
    sys.modules['ws_guest_themes'] = module
    spec.loader.exec_module(module)
    return module


def _desktop(raw: Any, where: str) -> dict | None:
    themes = guest_themes()
    try:
        return themes.resolve(raw, where)
    except themes.Invalid as exc:
        raise ConfigError(str(exc)) from None


def palette() -> dict:
    return json.loads(PALETTE_PATH.read_text(encoding='utf-8'))


class ConfigError(ValueError):
    """The configuration is invalid or a secret reference cannot be resolved."""


class SecretMissing(ConfigError):
    """The store answered that there is no such secret or field (not: that it cannot say)."""


@dataclass(frozen=True)
class OpenBao:
    url: str
    tls_ca: str | None
    tls_fingerprint: str | None
    token: 'SecretRef | None'
    role_id: 'SecretRef | None'
    secret_id: 'SecretRef | None'
    writer_role_id: 'SecretRef | None' = None  # the writer AppRole of OpsTend's app access; used by vault-password only
    writer_secret_id: 'SecretRef | None' = None


@dataclass(frozen=True)
class SecretRef:
    kind: str
    value: str
    bao: OpenBao | None = field(default=None, compare=False)

    def __str__(self) -> str:
        return f'<secret {self.kind}:{self.value}>'

    __repr__ = __str__

    def resolve(self) -> str:
        if self.kind == 'openbao':
            from .openbao import read_secret  # only configurations with OpenBao need the client
            return read_secret(self.bao, self.value)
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
    desktop: dict | None = None  # the resolved desktop theme block (guest/themes); None keeps the standard look
    vault_unlock: str = 'off'  # 'auto': the password manager opens without typing (see docs/apps.md)
    vault_password: 'SecretRef | None' = None  # openbao: reference of the user's master password (auto only)
    full_egress: bool = False  # not limited by the workstation's egress.blocked


@dataclass(frozen=True)
class Interface:
    """One NIC: net<i> and ipconfig<i> on Proxmox. The first interface is the management interface."""
    name: str
    bridge: str
    ip: str | None  # address/prefix; None with DHCP
    gateway: str | None = None
    dns: list[str] = field(default_factory=list)
    dhcp: bool = False
    vlan: int | None = None
    mac: str | None = None  # upper case; None: Proxmox picks one and it is kept
    routes: list[str] = field(default_factory=list)  # networks reached through this card's gateway


@dataclass(frozen=True)
class Gpu:
    profile: str
    hostmem_mib: int


@dataclass(frozen=True)
class SignIn:
    """A sign-in in front of the browser sessions (such as authentik's forward auth behind an
    OpsTend publication). The guest asks `check` about every request, with the request's
    cookies; a 2xx answer names the person in `user_header`, who gets the session of the
    guest user with that name."""
    check: str
    user_header: str = 'X-Authentik-Username'


@dataclass(frozen=True)
class Access:
    enabled: bool
    allowed_networks: list[str]
    tls_cert: SecretRef | None = None
    tls_key: SecretRef | None = None
    mirror_console: bool = False
    sign_in: SignIn | None = None
    quality: str = 'wan'  # browser stream profile: off, lan, wan, mobile
    encoder_preset: str = 'superfast'  # stream: x264 speed preset of Sunshine's software encoder
    encoder_threads: int = 2  # stream: Sunshine's min_threads
    phone: str = 'controls'  # browser on a phone: off, controls, format
    extra_characters: str = ''  # browser only: own characters for the mirrored console


@dataclass(frozen=True)
class Usb:
    host_devices: list[str] = field(default_factory=list)
    remote: str = 'off'


@dataclass(frozen=True)
class BookmarkSource:
    """A read-only list of web apps from OpsTend (its publications), read on the host, never in a guest."""
    url: str
    tls_fingerprint: str
    username: str
    password: 'SecretRef'


@dataclass(frozen=True)
class Tv:
    apps: list[str]
    jellyfin_url: str | None = None


@dataclass(frozen=True)
class Ambilight:
    wled: str
    port: int
    edges: list[dict]
    bottom_gap: float


@dataclass(frozen=True)
class Project:
    url: str
    path: str


@dataclass(frozen=True)
class Workspace:
    group: str = 'workspace'
    projects: list[Project] = field(default_factory=list)


@dataclass(frozen=True)
class Workstation:
    name: str
    vmid: int
    cores: int
    memory_mib: int
    disk_gib: int
    interfaces: list[Interface]
    gpu: Gpu
    screens: int
    users: list[User]
    browser: Access
    stream: Access
    reserved_cores: int | None = None
    memory_min_mib: int | None = None
    session: str = 'desktop'
    bundles: list[str] = field(default_factory=list)
    mood: str | None = None
    desktop: dict | None = None  # default desktop theme of users without their own `desktop`
    usb: Usb = field(default_factory=Usb)
    tv: Tv | None = None
    ambilight: Ambilight | None = None
    cec: bool = False
    console_users: list[str] = field(default_factory=list)  # who else may hold the GPU console
    follow_console: bool = False  # the console follows the person who starts a Moonlight desktop
    one_desktop: bool = False  # one desktop per holder: the browser shows the console; signing in takes it over
    apps: list[dict] = field(default_factory=list)
    volumes: dict[str, int] = field(default_factory=dict)  # volume name -> size in GiB (see VOLUMES)
    backup_exclude: list[str] = field(default_factory=list)  # paths a person chose to leave out of backups
    backup_always: list[str] = field(default_factory=list)  # paths that are backed up whatever the rules say
    workspace: Workspace | None = None
    repository: 'Repository | None' = None  # where backups of this workstation go
    backup_retention: dict = field(default_factory=lambda: {'daily': 7, 'weekly': 4, 'monthly': 6})
    backup_schedule: dict | None = None  # what `backup --due` does; None: no schedule

    @property
    def holder_vmid(self) -> int:
        """The config-only VM that holds the volumes while the workstation VM does not exist."""
        return self.vmid + HOLDER_OFFSET

    @property
    def network(self) -> Interface:
        """The management interface: SSH, browser URLs, kiosk and TLS certificate use its address."""
        return self.interfaces[0]

    @property
    def address(self) -> str:
        return self.network.ip.split('/')[0]
    egress_blocked: list[dict] = field(default_factory=list)  # [{'to': network, 'ports': []}]
    crash_dumps: bool = False  # off: a dump of a process with the GPU memory window mapped filled the guest's memory
    restart_force_days: int = 0  # 0: a desktop with something open is never restarted for an update


@dataclass(frozen=True)
class Repository:
    """A restic repository and what it takes to reach it; every secret is a reference."""
    kind: str  # sftp, rest, s3 or rclone
    url: str
    password: SecretRef
    env: dict[str, SecretRef]
    ssh_key: SecretRef | None
    known_host: str | None
    rclone_config: SecretRef | None
    targets: list[tuple[str, int]]  # (host or network, port): all the reader VM may connect to
    ca_cert: SecretRef | None = None  # the storage's own certificate authority, for https


@dataclass(frozen=True)
class BackupReader:
    """The short-lived VM that talks to the repository."""
    vmid: int
    bridge: str
    ip: str
    gateway: str
    dns: list[str]
    vlan: int | None = None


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
    bridge: str | None  # needed only by workstations with a network block
    image: str
    timezone: str | None = None  # None: the Proxmox node's time zone


@dataclass(frozen=True)
class HostDisplay:
    workstation: str
    connectors: list[str]
    resolution: str
    fps: int
    mode: str = 'stream'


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
    openbao: OpenBao | None = None
    bookmark_sources: dict[str, BookmarkSource] = field(default_factory=dict)
    path: str = field(default='', compare=False)
    backup_reader: BackupReader | None = None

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


_BAO: list[OpenBao | None] = [None]  # the openbao section of the configuration being parsed


def _secret(value: Any, where: str) -> SecretRef:
    ref = _str(_obj(value, where, {'ref'})['ref'], f'{where}.ref')
    kind, _, rest = ref.partition(':')
    if kind == 'openbao':
        if _BAO[0] is None:
            raise ConfigError(f'{where}.ref: an openbao: reference needs the openbao section')
        if not OPENBAO_REF_RE.fullmatch(rest):
            raise ConfigError(f'{where}.ref: expected openbao:MOUNT/PATH#FIELD')
        return SecretRef('openbao', rest, _BAO[0])
    if kind == 'env' and ENV_RE.fullmatch(rest):
        return SecretRef('env', rest)
    if kind == 'file' and rest.startswith('/') and '\n' not in rest:
        return SecretRef('file', rest)
    raise ConfigError(f'{where}.ref: expected env:NAME, file:/absolute/path or openbao:MOUNT/PATH#FIELD')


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


BROWSER_QUALITIES = ('off', 'lan', 'wan', 'mobile')
# The mirrored console gets key codes: a character the US layout lacks needs the same free key on both
# screens. Twelve are free beside the fixed ones (guest/ws-keys); a letter and its capital share one.
FIXED_CHARACTERS = 'äöüß€§°'
STANDARD_CHARACTERS = 'éèàçñêâîôûùµ'
FREE_KEYS = 12
BROWSER_PHONE = ('off', 'controls', 'format')


def _own_characters(own: str) -> list[str]:
    """The characters of `own` that need a key, in small letters."""
    return [c for c in dict.fromkeys(own.lower()) if c not in FIXED_CHARACTERS]


def mirror_keys(own: str) -> str:
    """What gets the free keys: the own characters, then the standard set as far as keys are left."""
    return ''.join(dict.fromkeys(_own_characters(own) + list(STANDARD_CHARACTERS)))[:FREE_KEYS]


def displaced_characters(own: str) -> str:
    """The standard characters that own ones leave without a key."""
    return ''.join(c for c in STANDARD_CHARACTERS if c not in mirror_keys(own))


def _extra_characters(value: Any, where: str) -> str:
    own = _str(value, where) if value != '' else ''
    # what the browser sends for these is known: Latin-1 beyond ASCII, and œ
    wrong = [c for c in own if not (c in 'œŒ€' or (0xa0 < ord(c) <= 0xff and ord(c) != 0xad))]
    if wrong:
        raise ConfigError(f'{where}: {" ".join(map(repr, wrong))} cannot be given a key; Latin-1 characters and œ can')
    if len(_own_characters(own)) > FREE_KEYS:
        raise ConfigError(f'{where}: {len(_own_characters(own))} characters need a key each, {FREE_KEYS} are free')
    return own


def _access(value: Any, where: str, tls: bool) -> Access:
    optional = ({'allowed_networks', 'tls_cert', 'tls_key', 'mirror_console', 'sign_in', 'quality', 'phone', 'extra_characters'} if tls
                else {'allowed_networks', 'encoder_preset', 'encoder_threads'})
    d = _obj(value, where, {'enabled'}, optional)
    enabled = _bool(d['enabled'], f'{where}.enabled')
    nets = [_cidr(n, f'{where}.allowed_networks') for n in _list(d.get('allowed_networks', []), f'{where}.allowed_networks')]
    if enabled and not nets:
        raise ConfigError(f'{where}.allowed_networks: name at least one network when enabled')
    cert = _secret(d['tls_cert'], f'{where}.tls_cert') if 'tls_cert' in d else None
    key = _secret(d['tls_key'], f'{where}.tls_key') if 'tls_key' in d else None
    if (cert is None) != (key is None):
        raise ConfigError(f'{where}: tls_cert and tls_key go together')
    mirror = _bool(d.get('mirror_console', False), f'{where}.mirror_console')
    sign_in = _sign_in(d['sign_in'], f'{where}.sign_in') if d.get('sign_in') is not None else None
    quality = _str(d.get('quality', 'wan'), f'{where}.quality')
    if quality not in BROWSER_QUALITIES:
        raise ConfigError(f'{where}.quality: expected one of {", ".join(BROWSER_QUALITIES)}')
    phone = _str(d.get('phone', 'controls'), f'{where}.phone')
    if phone not in BROWSER_PHONE:
        raise ConfigError(f'{where}.phone: expected one of {", ".join(BROWSER_PHONE)}')
    if phone == 'format' and quality == 'off':
        raise ConfigError(f'{where}.phone: format needs a quality other than off (the page carries the phone script)')
    preset = _str(d.get('encoder_preset', 'superfast'), f'{where}.encoder_preset')
    if preset not in ENCODER_PRESETS:
        raise ConfigError(f'{where}.encoder_preset: expected one of {", ".join(ENCODER_PRESETS)}')
    threads = _int(d.get('encoder_threads', 2), f'{where}.encoder_threads', 1, 16)
    extra = _extra_characters(d.get('extra_characters', ''), f'{where}.extra_characters')
    return Access(enabled, nets, cert, key, mirror, sign_in, quality, preset, threads, phone, extra)


SIGN_IN_PATH_RE = re.compile(r'/[A-Za-z0-9._~/-]{0,200}')
SIGN_IN_HOST_RE = re.compile(r'[A-Za-z0-9.-]{1,253}')
SIGN_IN_HEADER_RE = re.compile(r'X-[A-Za-z0-9-]{1,60}')


def _sign_in(value: Any, where: str) -> SignIn:
    d = _obj(value, where, {'check'}, {'user_header'})
    check = _str(d['check'], f'{where}.check')
    url = urllib.parse.urlsplit(check)
    if (url.scheme != 'https' or not SIGN_IN_HOST_RE.fullmatch(url.hostname or '') or url.username or url.query
            or url.fragment or not SIGN_IN_PATH_RE.fullmatch(url.path)):
        raise ConfigError(f'{where}.check: expected https://host[:port]/path')
    header = _str(d.get('user_header', 'X-Authentik-Username'), f'{where}.user_header')
    if not SIGN_IN_HEADER_RE.fullmatch(header):
        raise ConfigError(f'{where}.user_header: expected a header X-...')
    return SignIn(check, header)


def _ip_interface(value: Any, where: str) -> str:
    text = _str(value, where)
    try:
        iface = ipaddress.ip_interface(text)
    except ValueError:
        raise ConfigError(f'{where}: expected address/prefix') from None
    if '/' not in text:
        raise ConfigError(f'{where}: expected address/prefix')
    return str(iface)


def _interface(value: Any, where: str) -> Interface:
    d = _obj(value, where, {'name', 'bridge'}, {'vlan', 'mac', 'dhcp', 'ip', 'gateway', 'dns', 'routes'})
    name = _str(d['name'], f'{where}.name', IFACE_NAME_RE)
    bridge = _str(d['bridge'], f'{where}.bridge', BRIDGE_RE)
    vlan = _int(d['vlan'], f'{where}.vlan', 1, 4094) if 'vlan' in d else None
    mac = None
    if 'mac' in d:
        mac = _str(d['mac'], f'{where}.mac', MAC_RE).upper()
        if int(mac[:2], 16) & 1 or mac == '00:00:00:00:00:00':
            raise ConfigError(f'{where}.mac: expected a unicast address')
    dhcp = _bool(d.get('dhcp', False), f'{where}.dhcp')
    if dhcp == ('ip' in d):
        raise ConfigError(f'{where}: set exactly one of dhcp: true and ip')
    ip = None if dhcp else _ip_interface(d['ip'], f'{where}.ip')
    gateway = None
    if 'gateway' in d:
        if dhcp:
            raise ConfigError(f'{where}.gateway: a DHCP interface takes its gateway from DHCP')
        gateway = _addr(d['gateway'], f'{where}.gateway')
        if ipaddress.ip_address(gateway) not in ipaddress.ip_interface(ip).network:
            raise ConfigError(f'{where}.gateway: expected an address in {ipaddress.ip_interface(ip).network}')
    dns = [_addr(a, f'{where}.dns') for a in _list(d.get('dns', []), f'{where}.dns', 0, 3)]
    routes = [_cidr(n, f'{where}.routes') for n in _list(d.get('routes', []), f'{where}.routes', 0, MAX_ROUTES)]
    if routes and not dhcp and gateway is None:
        raise ConfigError(f'{where}.routes: needs a gateway on this interface (its own or by DHCP)')
    family = 4 if dhcp else ipaddress.ip_interface(ip).version
    for net in map(ipaddress.ip_network, routes):
        if net.version != family:
            raise ConfigError(f'{where}.routes: {net}: expected IPv{family}, like the interface\'s gateway')
        if net.prefixlen == 0:
            raise ConfigError(f'{where}.routes: {net} is the default route; name networks')
    return Interface(name, bridge, ip, gateway, dns, dhcp, vlan, mac, routes)


def _interfaces(value: Any, where: str, source_network: str) -> list[Interface]:
    out = [_interface(v, f'{where}[{i}]') for i, v in enumerate(_list(value, where, 1, MAX_INTERFACES))]
    if len({i.name for i in out}) != len(out):
        raise ConfigError(f'{where}: names must be unique')
    if len({(i.bridge, i.vlan) for i in out}) != len(out):
        raise ConfigError(f'{where}: two interfaces on the same bridge and VLAN')
    if sum(i.gateway is not None for i in out) > 1:
        raise ConfigError(f'{where}: at most one interface may have a gateway (the default route)')
    if len(dict.fromkeys(a for i in out for a in i.dns)) > 3:
        raise ConfigError(f'{where}: at most 3 DNS servers together (Proxmox keeps one list per VM)')
    nets = [ipaddress.ip_interface(i.ip).network for i in out if i.ip]
    for a in range(len(nets)):
        for b in range(a + 1, len(nets)):
            if nets[a].version == nets[b].version and nets[a].overlaps(nets[b]):
                raise ConfigError(f'{where}: the networks {nets[a]} and {nets[b]} overlap')
    routes = [ipaddress.ip_network(r) for i in out for r in i.routes]
    if routes and len(out) == 1:
        raise ConfigError(f'{where}[0].routes: of use only with more than one interface')
    if len(set(routes)) != len(routes):
        raise ConfigError(f'{where}: a network in routes belongs to only one interface')
    for route in routes:
        for net in nets:
            if route.version == net.version and route.subnet_of(net):
                raise ConfigError(f'{where}: routes: {route} is in the attached network {net}')
    mgmt = out[0]
    if mgmt.dhcp:
        raise ConfigError(f'{where}[0]: the first interface is the management interface; it needs a static ip')
    source = ipaddress.ip_network(source_network)
    mgmt_net = ipaddress.ip_interface(mgmt.ip).network
    if mgmt.gateway is None and not (source.version == mgmt_net.version and source.subnet_of(mgmt_net)):
        raise ConfigError(f'provisioning.source_network: must lie in the management network {mgmt_net} '
                          f'({where}[0]), or that interface carries the gateway')
    return out


def _workstation(value: Any, i: int, bridge: str | None = None, source_network: str = '0.0.0.0/0') -> Workstation:
    w = f'workstations[{i}]'
    d = _obj(value, w, {'name', 'vmid', 'cores', 'memory_mib', 'disk_gib', 'gpu', 'users', 'browser', 'stream'},
             {'network', 'interfaces', 'screens', 'reserved_cores', 'memory_min_mib', 'session', 'bundles', 'mood', 'desktop', 'usb',
              'tv', 'ambilight', 'cec', 'console_users', 'follow_console', 'one_desktop', 'apps', 'volumes', 'workspace', 'backup', 'egress',
              'restart_force_days', 'crash_dumps'})
    if ('network' in d) == ('interfaces' in d):
        raise ConfigError(f'{w}: set network or interfaces, not both' if 'network' in d else f'{w}: set network or interfaces')
    if 'network' in d:
        net = _obj(d['network'], f'{w}.network', {'ip', 'gateway'}, {'dns'})
        if bridge is None:
            raise ConfigError(f'{w}.network: needs defaults.bridge')
        interfaces = [Interface('main', bridge, _ip_interface(net['ip'], f'{w}.network.ip'),
                                _addr(net['gateway'], f'{w}.network.gateway'),
                                [_addr(a, f'{w}.network.dns') for a in _list(net.get('dns', []), f'{w}.network.dns', 0, 3)])]
    else:
        interfaces = _interfaces(d['interfaces'], f'{w}.interfaces', source_network)
    g = _obj(d['gpu'], f'{w}.gpu', {'profile'}, {'hostmem_mib'})
    profile = _str(g['profile'], f'{w}.gpu.profile')
    if profile not in PROFILES:
        raise ConfigError(f'{w}.gpu.profile: expected one of {", ".join(PROFILES)}')
    hostmem = _int(g.get('hostmem_mib', 4096), f'{w}.gpu.hostmem_mib', 512, 32768) if profile == 'venus' else 0
    default_desktop = _desktop(d['desktop'], f'{w}.desktop') if 'desktop' in d else None
    users = []
    for j, u in enumerate(_list(d['users'], f'{w}.users', 1, 16)):
        uw = f'{w}.users[{j}]'
        u = _obj(u, uw, {'name', 'password'}, {'console', 'browser', 'desktop', 'theme', 'animated', 'vault_unlock', 'vault_password', 'full_egress'})
        console = _bool(u.get('console', False), f'{uw}.console')
        browser = _bool(u.get('browser', not console), f'{uw}.browser')
        if ('theme' in u or 'animated' in u) and 'desktop' in u:
            raise ConfigError(f'{uw}: use either desktop or the older theme/animated, not both')
        if 'theme' in u or 'animated' in u:   # the older short form
            raw = {'theme': u.get('theme'), 'wallpaper': {'animated': u.get('animated', True)}} if u.get('theme') else None
            desktop = _desktop(raw, f'{uw}.desktop')
        elif 'desktop' in u:
            desktop = _desktop(u['desktop'], f'{uw}.desktop')
        else:
            desktop = default_desktop
        name = _str(u['name'], f'{uw}.name', USER_RE)
        unlock = _str(u.get('vault_unlock', 'off'), f'{uw}.vault_unlock')
        if unlock not in ('off', 'auto'):
            raise ConfigError(f'{uw}.vault_unlock: expected off or auto')
        vault_password = None
        if unlock == 'auto':
            if _BAO[0] is None:
                raise ConfigError(f'{uw}.vault_unlock: auto keeps the master password in OpenBao and needs the openbao section')
            vault_password = _secret(u.get('vault_password', {'ref': f'openbao:opstend/apps/workstation/{d["name"]}/{name}#vault'}),
                                     f'{uw}.vault_password')
            if vault_password.kind != 'openbao':
                raise ConfigError(f'{uw}.vault_password: expected an openbao: reference')
        elif 'vault_password' in u:
            raise ConfigError(f'{uw}.vault_password: only with vault_unlock: auto')
        full = _bool(u.get('full_egress', False), f'{uw}.full_egress')
        if full and 'egress' not in d:
            raise ConfigError(f'{uw}.full_egress: only with egress.blocked')
        users.append(User(name, _secret(u['password'], f'{uw}.password'), console, browser,
                          desktop, unlock, vault_password, full))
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
    cores = _int(d['cores'], f'{w}.cores', 1, 128)
    memory = _int(d['memory_mib'], f'{w}.memory_mib', 2048, 1048576)
    reserved = _int(d['reserved_cores'], f'{w}.reserved_cores', 1, cores) if 'reserved_cores' in d else None
    floor = _int(d['memory_min_mib'], f'{w}.memory_min_mib', 1024, memory) if 'memory_min_mib' in d else None
    session = _str(d.get('session', 'desktop'), f'{w}.session')
    if session not in SESSIONS:
        raise ConfigError(f'{w}.session: expected one of {", ".join(SESSIONS)}')
    raw_browser = d.get('browser')
    if session == 'tv' and isinstance(raw_browser, dict) and raw_browser.get('phone') == 'format':
        raise ConfigError(f'{w}.browser.phone: format needs session desktop (the TV picture keeps its size)')
    bundles = [_str(b, f'{w}.bundles') for b in _list(d.get('bundles', []), f'{w}.bundles', 0, len(BUNDLES))]
    if not set(bundles) <= set(BUNDLES) or len(set(bundles)) != len(bundles):
        raise ConfigError(f'{w}.bundles: expected distinct entries of {", ".join(BUNDLES)}')
    mood = None
    if d.get('mood') is not None:
        mood = _str(d['mood'], f'{w}.mood')
        if mood not in palette()['moods']:
            raise ConfigError(f'{w}.mood: not a mood of the palette (guest/moods.json)')
    usb = _usb(d.get('usb', {}), f'{w}.usb')
    tv_only = [k for k in ('tv', 'ambilight', 'cec') if k in d]
    if tv_only and session != 'tv':
        raise ConfigError(f'{w}: {", ".join(tv_only)} need session tv')
    if session == 'tv' and not any(u.console for u in users):
        raise ConfigError(f'{w}.users: session tv needs a console user (the TV is the GPU console)')
    tv = None
    if session == 'tv':
        t = _obj(d.get('tv', {}), f'{w}.tv', set(), {'apps', 'jellyfin_url'})
        apps = [_str(a, f'{w}.tv.apps') for a in _list(t.get('apps', list(TV_APPS)), f'{w}.tv.apps', 0, len(TV_APPS))]
        if not set(apps) <= set(TV_APPS) or len(set(apps)) != len(apps):
            raise ConfigError(f'{w}.tv.apps: expected distinct entries of {", ".join(TV_APPS)}')
        url = t.get('jellyfin_url')
        if url is not None and not re.fullmatch(r'https?://[A-Za-z0-9.:\[\]-]+(/[A-Za-z0-9._~/-]*)?', _str(url, f'{w}.tv.jellyfin_url')):
            raise ConfigError(f'{w}.tv.jellyfin_url: expected http(s)://host[:port][/path]')
        tv = Tv(apps, url)
    cec = _bool(_obj(d['cec'], f'{w}.cec', {'enabled'})['enabled'], f'{w}.cec.enabled') if 'cec' in d else False
    console_users = [_str(n, f'{w}.console_users', USER_RE) for n in _list(d.get('console_users', []), f'{w}.console_users', 0, 16)]
    one_desktop = _bool(d.get('one_desktop', False), f'{w}.one_desktop')
    follow = _bool(d.get('follow_console', False), f'{w}.follow_console') or one_desktop  # one_desktop needs the entries
    console = next((u.name for u in users if u.console), None)
    if not set(console_users) <= {u.name for u in users} or len(set(console_users)) != len(console_users):
        raise ConfigError(f'{w}.console_users: expected distinct names of {w}.users')
    holders = ([console] if console else []) + [n for n in console_users if n != console]
    if one_desktop and not (isinstance(d.get('browser'), dict) and d['browser'].get('enabled') is True):
        raise ConfigError(f'{w}.one_desktop: needs the browser enabled (it shows the console)')
    if (console_users or follow) and (console is None or not stream.enabled):
        raise ConfigError(f'{w}.console_users: needs a console user and an enabled stream')
    if console_users and session == 'tv':
        raise ConfigError(f'{w}.console_users: not with session tv (the TV console has one holder)')
    if follow and len(holders) < 2:
        raise ConfigError(f'{w}.follow_console: needs at least two users who may hold the console')
    apps = _list(d.get('apps', []), f'{w}.apps', 0, 32)
    try:
        guest_apps().validate(apps, [u.name for u in users])
    except ValueError as exc:
        raise ConfigError(f'{w}.{exc}' if str(exc).startswith('apps') else f'{w}.apps: {exc}') from None
    if any(u.vault_unlock == 'auto' for u in users) and not any(
            a.get('id') == 'google-chrome' and (a.get('options') or {}).get('bitwarden_server') for a in apps):
        raise ConfigError(f'{w}.users: vault_unlock auto needs the google-chrome app with options.bitwarden_server')
    volumes = _volumes(d['volumes'], f'{w}.volumes') if 'volumes' in d else {}
    workspace = _workspace(d['workspace'], f'{w}.workspace') if 'workspace' in d else None
    if workspace is None and 'workspace' in volumes:
        workspace = Workspace()
    group = workspace.group if workspace is not None else Workspace().group if 'library' in volumes else None
    if group is not None and group in {u.name for u in users} | {'root', 'wsadmin'}:
        raise ConfigError(f'{w}.workspace.group: must not be the name of a user')
    if 'library' in volumes and 'shared' in {u.name for u in users}:
        raise ConfigError(f'{w}.users: the name shared is the shared folder of the library volume')
    apps = [_app_secrets(a, f'{w}.apps') for a in apps]
    backup = _obj(d.get('backup', {}), f'{w}.backup', set(), {'exclude', 'always', 'repository', 'retention', 'schedule'})
    return Workstation(
        name=_str(d['name'], f'{w}.name', NAME_RE),
        vmid=_int(d['vmid'], f'{w}.vmid', 100, 999999999 - HOLDER_OFFSET),
        cores=cores,
        memory_mib=memory,
        disk_gib=_int(d['disk_gib'], f'{w}.disk_gib', 16, 65536),
        interfaces=interfaces,
        gpu=Gpu(profile, hostmem),
        screens=screens,
        users=users,
        browser=_access(d['browser'], f'{w}.browser', tls=True),
        stream=stream,
        reserved_cores=reserved,
        memory_min_mib=floor,
        session=session,
        bundles=bundles,
        mood=mood,
        desktop=default_desktop,
        usb=usb,
        tv=tv,
        ambilight=_ambilight(d['ambilight'], f'{w}.ambilight') if 'ambilight' in d else None,
        cec=cec,
        console_users=console_users,
        follow_console=follow,
        one_desktop=one_desktop,
        apps=apps,
        volumes=volumes,
        workspace=workspace,
        backup_exclude=_data_paths(backup.get('exclude', []), f'{w}.backup.exclude'),
        backup_always=_data_paths(backup.get('always', []), f'{w}.backup.always'),
        repository=_repository(backup['repository'], f'{w}.backup.repository', d['name']) if 'repository' in backup else None,
        backup_retention=_retention(backup.get('retention', {}), f'{w}.backup.retention'),
        backup_schedule=_schedule(backup['schedule'], f'{w}.backup', 'repository' in backup)
        if 'schedule' in backup else None,
        crash_dumps=_bool(d.get('crash_dumps', False), f'{w}.crash_dumps'),
        egress_blocked=_egress(d['egress'], f'{w}.egress') if 'egress' in d else [],
        restart_force_days=_int(d.get('restart_force_days', 0), f'{w}.restart_force_days', 0, 365),
    )


def _egress(value: Any, where: str) -> list[dict]:
    """Targets the desktop users may not open: addresses or networks, never names, and ports."""
    d = _obj(value, where, {'blocked'})
    out = []
    for i, entry in enumerate(_list(d['blocked'], f'{where}.blocked', 1, 64)):
        w = f'{where}.blocked[{i}]'
        e = _obj(entry, w, {'to'}, {'ports'})
        to = _str(e['to'], f'{w}.to')
        try:
            if '%' in to:
                raise ValueError
            net = ipaddress.ip_network(to, strict=True)
        except ValueError:
            raise ConfigError(f'{w}.to: an IP address or a network like 10.0.0.0/24, not a name') from None
        ports = [_int(x, f'{w}.ports', 1, 65535) for x in _list(e['ports'], f'{w}.ports', 1, 32)] if 'ports' in e else []
        out.append({'to': str(net), 'ports': ports})
    return out


def _data_paths(value: Any, where: str) -> list[str]:
    """Files or folders on the data disks, written out in full."""
    paths = _list(value, where, 0, 256)
    for i, path in enumerate(paths):
        parts = path.split('/') if isinstance(path, str) else []
        if (len(parts) < 3 or parts[0] != '' or parts[1] not in ('home', 'workspace', 'library') or len(path) > 1000
                or not path.isprintable() or any(x in ('', '.', '..') for x in parts[2:])):
            raise ConfigError(f'{where}[{i}]: a full path below /home, /workspace or /library')
    return paths


_REPO_HOST = r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?'
_REPO_PATH = r'[A-Za-z0-9._~/-]*'
REPOSITORY_URLS = {  # no user name with a password, no spaces, nothing that starts like an option
    'sftp': (re.compile(rf'sftp:(?:[A-Za-z0-9._-]+@)?(?P<host>{_REPO_HOST}):{_REPO_PATH}'),
             re.compile(rf'sftp://(?:[A-Za-z0-9._-]+@)?(?P<host>{_REPO_HOST})(?::(?P<port>[0-9]{{1,5}}))?/{_REPO_PATH}')),
    'rest': (re.compile(rf'rest:https://(?P<host>{_REPO_HOST})(?::(?P<port>[0-9]{{1,5}}))?(?:/{_REPO_PATH})?'),),
    's3': (re.compile(rf's3:https://(?P<host>{_REPO_HOST})(?::(?P<port>[0-9]{{1,5}}))?/{_REPO_PATH}'),),
    'rclone': (re.compile(rf'rclone:[A-Za-z0-9_][A-Za-z0-9_.-]*:{_REPO_PATH}'),),
}
REPOSITORY_ENV = ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'AWS_DEFAULT_REGION',
                  'RESTIC_REST_USERNAME', 'RESTIC_REST_PASSWORD')
KNOWN_HOST_RE = re.compile(r'[A-Za-z0-9.\[\]:_-]+ (ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]{3}) [A-Za-z0-9+/=]+')


def _retention(value: Any, where: str) -> dict:
    keep = _obj(value, where, set(), {'daily', 'weekly', 'monthly'})
    out = {'daily': 7, 'weekly': 4, 'monthly': 6, **keep}
    if not all(type(n) is int and 0 <= n <= 1000 for n in out.values()):
        raise ConfigError(f'{where}: daily, weekly and monthly are whole numbers from 0 to 1000')
    return out


def _schedule(value: Any, where: str, has_repository: bool) -> dict:
    d = _obj(value, f'{where}.schedule', set(), {'at', 'max_age_days', 'retention', 'restore_test', 'webhook'})
    if not has_repository:
        raise ConfigError(f'{where}.schedule: needs {where}.repository')
    out = {'at': '03:00', 'max_age_days': 3, 'retention': False, 'restore_test': True, **d}
    if not isinstance(out['at'], str) or not re.fullmatch(r'([01][0-9]|2[0-3]):[0-5][0-9]', out['at']):
        raise ConfigError(f'{where}.schedule.at: a time of day as HH:MM')
    if type(out['max_age_days']) is not int or not 1 <= out['max_age_days'] <= 365:
        raise ConfigError(f'{where}.schedule.max_age_days: a whole number from 1 to 365')
    for key in ('retention', 'restore_test'):
        if type(out[key]) is not bool:
            raise ConfigError(f'{where}.schedule.{key}: true or false')
    if 'webhook' in out:
        out['webhook'] = _secret(out['webhook'], f'{where}.schedule.webhook')
    return out


def _repository(value: Any, where: str, name: str) -> Repository:
    d = _obj(value, where, {'url'}, {'password', 'env', 'ssh_key', 'known_host', 'rclone_config', 'allow', 'ca_cert'})
    url = _str(d['url'], f'{where}.url')
    kind = url.partition(':')[0]
    match = next((m for p in REPOSITORY_URLS.get(kind, ()) if (m := p.fullmatch(url))), None)
    if match is None:
        raise ConfigError(f'{where}.url: expected sftp:user@host:/path, sftp://user@host:port//path, rest:https://..., '
                          f's3:https://... or rclone:remote:path, without a password in it')
    targets = []
    if kind != 'rclone':
        port = match.groupdict().get('port') or (22 if kind == 'sftp' else 443)
        targets.append((match['host'], _int(int(port), f'{where}.url port', 1, 65535)))
    for i, item in enumerate(_list(d.get('allow', []), f'{where}.allow', 0, 16)):
        host, _, port = _str(item, f'{where}.allow[{i}]').rpartition(':')
        try:
            if '/' in host:
                host = str(ipaddress.ip_network(host))
            elif not re.fullmatch(_REPO_HOST, host):
                raise ValueError
            targets.append((host, _int(int(port), f'{where}.allow[{i}]', 1, 65535)))
        except ValueError:
            raise ConfigError(f'{where}.allow[{i}]: expected host:port or network/bits:port') from None
    if 'password' in d:
        password = _secret(d['password'], f'{where}.password')
    elif _BAO[0] is not None:
        password = SecretRef('openbao', f'opstend/apps/workstation/{name}/backup#password', _BAO[0])
    else:
        raise ConfigError(f'{where}.password: required without the openbao section')
    env_in = d.get('env', {})
    if not isinstance(env_in, dict) or set(env_in) - set(REPOSITORY_ENV):
        raise ConfigError(f'{where}.env: only {", ".join(REPOSITORY_ENV)}')
    env = {k: _secret(v, f'{where}.env.{k}') for k, v in env_in.items()}
    ssh_key = _secret(d['ssh_key'], f'{where}.ssh_key') if 'ssh_key' in d else None
    known = _str(d['known_host'], f'{where}.known_host', KNOWN_HOST_RE) if 'known_host' in d else None
    rclone = _secret(d['rclone_config'], f'{where}.rclone_config') if 'rclone_config' in d else None
    if kind == 'sftp' and (ssh_key is None or known is None):
        raise ConfigError(f'{where}: sftp needs ssh_key and known_host (the host key line of the server)')
    if kind == 'rclone' and (rclone is None or not targets):
        raise ConfigError(f'{where}: rclone needs rclone_config and allow (what it may connect to)')
    ca = _secret(d['ca_cert'], f'{where}.ca_cert') if 'ca_cert' in d else None
    if ca is not None and kind == 'sftp':
        raise ConfigError(f'{where}.ca_cert: sftp has no certificates; it pins the host key (known_host)')
    return Repository(kind, url, password, env, ssh_key, known, rclone, targets, ca)


def _reader(value: Any) -> BackupReader:
    d = _obj(value, 'backup_reader', {'vmid', 'bridge', 'ip', 'gateway', 'dns'}, {'vlan'})
    ip = _str(d['ip'], 'backup_reader.ip')
    try:
        if '/' not in ip:
            raise ValueError
        ip = str(ipaddress.ip_interface(ip))
    except ValueError:
        raise ConfigError('backup_reader.ip: expected address/bits') from None
    return BackupReader(_int(d['vmid'], 'backup_reader.vmid', 100, 999999999),
                        _str(d['bridge'], 'backup_reader.bridge', BRIDGE_RE), ip,
                        _addr(d['gateway'], 'backup_reader.gateway'),
                        [_addr(x, 'backup_reader.dns') for x in _list(d['dns'], 'backup_reader.dns', 1, 3)],
                        _int(d['vlan'], 'backup_reader.vlan', 1, 4094) if 'vlan' in d else None)


def _volumes(value: Any, where: str) -> dict[str, int]:
    d = _obj(value, where, set(), set(VOLUMES))
    out = {}
    for name in VOLUMES:
        if name in d:
            v = _obj(d[name], f'{where}.{name}', {'size_gib'})
            out[name] = _int(v['size_gib'], f'{where}.{name}.size_gib', 2, 65536)
    return out


def _workspace(value: Any, where: str) -> Workspace:
    d = _obj(value, where, set(), {'group', 'projects'})
    projects = []
    for i, item in enumerate(_list(d.get('projects', []), f'{where}.projects', 0, 128)):
        pw = f'{where}.projects[{i}]'
        o = _obj(item, pw, {'url', 'path'})
        url = _str(o['url'], f'{pw}.url', PROJECT_URL_RE)  # https only, no credentials in the URL
        path = _str(o['path'], f'{pw}.path', PROJECT_PATH_RE)
        if any(part.startswith('.') for part in path.split('/')):
            raise ConfigError(f'{pw}.path: no part may start with a dot')
        projects.append(Project(url, path))
    paths = [p.path for p in projects]
    if len(set(paths)) != len(paths):
        raise ConfigError(f'{where}.projects: paths must be unique')
    for a in paths:
        if any(b != a and b.startswith(a + '/') for b in paths):
            raise ConfigError(f'{where}.projects: {a} contains another project')
    return Workspace(_str(d.get('group', 'workspace'), f'{where}.group', WORKSPACE_GROUP_RE), projects)


USER_RE_SOURCE = re.compile(r'^[A-Za-z0-9._@-]{1,64}$')


def chrome_sources(app: dict) -> list[str]:
    """Dynamic bookmark lists an app entry refers to: in its managed bookmarks and in its sets."""
    opts = app.get('options') or {}
    out = _sources_of(opts.get('bookmarks', []))
    for one in opts.get('sets', []) if isinstance(opts.get('sets'), list) else []:
        out += _sources_of(one.get('bookmarks') if isinstance(one, dict) else [])
    return out


def _sources_of(items: Any) -> list[str]:
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            if 'source' in item:
                out.append(item['source'])
            out += _sources_of(item.get('children'))
    return out


def _app_secrets(app: dict, where: str) -> dict:
    """Replace the secret references of an app's options (the AI gateway's key and authority) by SecretRef
    objects; they are read only when the guest document is made, never stored in a plan or log."""
    gw = (app.get('options') or {}).get('gateway')
    if not isinstance(gw, dict):
        return app
    gw = dict(gw)
    gw['keys'] = {u: _secret(k, f'{where}[{app["id"]}].gateway.keys.{u}') if isinstance(k, dict) else k for u, k in gw['keys'].items()}
    if isinstance(gw.get('ca'), dict):
        gw['ca'] = _secret(gw['ca'], f'{where}[{app["id"]}].gateway.ca')
    return {**app, 'options': {**app['options'], 'gateway': gw}}


def _usb(value: Any, where: str) -> Usb:
    d = _obj(value, where, set(), {'host_devices', 'remote'})
    ids = [_str(i, f'{where}.host_devices', USB_ID_RE) for i in _list(d.get('host_devices', []), f'{where}.host_devices', 0, 4)]
    if len(set(ids)) != len(ids):
        raise ConfigError(f'{where}.host_devices: must be unique')
    remote = _str(d.get('remote', 'off'), f'{where}.remote')
    if remote not in ('off', 'usbip'):
        raise ConfigError(f'{where}.remote: expected off or usbip')
    return Usb(ids, remote)


def _ambilight(value: Any, where: str) -> Ambilight:
    d = _obj(value, where, {'wled'}, {'port', 'edges', 'bottom_gap'})
    edges = []
    for i, e in enumerate(_list(d.get('edges', DEFAULT_EDGES), f'{where}.edges', 1, 8)):
        ew = f'{where}.edges[{i}]'
        e = _obj(e, ew, {'side', 'count', 'direction'})
        side, direction = _str(e['side'], f'{ew}.side'), _str(e['direction'], f'{ew}.direction')
        if side not in EDGE_SIDES or direction not in EDGE_DIRECTIONS:
            raise ConfigError(f'{ew}: side is one of {", ".join(EDGE_SIDES)}, direction one of {", ".join(EDGE_DIRECTIONS)}')
        edges.append({'side': side, 'count': _int(e['count'], f'{ew}.count', 1, 1000), 'direction': direction})
    gap = d.get('bottom_gap', 0.07)
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or not 0 <= gap < 0.9:
        raise ConfigError(f'{where}.bottom_gap: expected a fraction from 0 to 0.9')
    return Ambilight(_addr(d['wled'], f'{where}.wled'), _int(d.get('port', 4048), f'{where}.port', 1, 65535), edges, float(gap))


def _openbao(value: Any) -> OpenBao:
    d = _obj(value, 'openbao', {'url'}, {'tls_ca', 'tls_fingerprint', 'token', 'approle', 'writer'})
    url = _str(d['url'], 'openbao.url')
    if not re.fullmatch(r'https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?/?', url):
        raise ConfigError('openbao.url: expected https://host[:port]')
    ca = d.get('tls_ca')
    fingerprint = d.get('tls_fingerprint')
    if ca is None and fingerprint is None:
        raise ConfigError('openbao: set tls_ca or tls_fingerprint; TLS is always verified')
    if ca is not None and not _str(ca, 'openbao.tls_ca').startswith('/'):
        raise ConfigError('openbao.tls_ca: expected an absolute path')
    if fingerprint is not None:
        fingerprint = _str(fingerprint, 'openbao.tls_fingerprint', FINGERPRINT_RE).upper()
    if ('token' in d) == ('approle' in d):
        raise ConfigError('openbao: set exactly one of token and approle')
    token = role = secret = None
    if 'token' in d:
        token = _secret(d['token'], 'openbao.token')
    else:
        a = _obj(d['approle'], 'openbao.approle', {'role_id', 'secret_id'})
        role, secret = _secret(a['role_id'], 'openbao.approle.role_id'), _secret(a['secret_id'], 'openbao.approle.secret_id')
    w_role = w_secret = None
    if 'writer' in d:
        w = _obj(d['writer'], 'openbao.writer', {'approle'})
        a = _obj(w['approle'], 'openbao.writer.approle', {'role_id', 'secret_id'})
        w_role, w_secret = _secret(a['role_id'], 'openbao.writer.approle.role_id'), _secret(a['secret_id'], 'openbao.writer.approle.secret_id')
    for ref in (token, role, secret, w_role, w_secret):
        if ref is not None and ref.kind == 'openbao':
            raise ConfigError('openbao: its own credentials cannot come from OpenBao')
    return OpenBao(url.rstrip('/'), ca, fingerprint, token, role, secret, w_role, w_secret)


def parse_config(data: Any, path: str = '') -> Config:
    d = _obj(data, 'configuration', {'service', 'environment', 'proxmox', 'provisioning', 'defaults', 'workstations'},
             {'host_display', 'gtt_margin_mib', 'mem_margin_mib', 'openbao', 'bookmark_sources', 'backup_reader'})
    if d['service'] != 'workstation':
        raise ConfigError('service: expected "workstation"')
    _BAO[0] = None
    bao = _openbao(d['openbao']) if d.get('openbao') is not None else None
    _BAO[0] = bao
    try:
        return _parse(d, bao, path)
    finally:
        _BAO[0] = None


def _parse(d: dict, bao: OpenBao | None, path: str) -> Config:
    proxmox = _proxmox(d['proxmox'])
    p = _obj(d['provisioning'], 'provisioning', {'ssh_key', 'ssh_public_key', 'source_network'})
    prov = Provisioning(_secret(p['ssh_key'], 'provisioning.ssh_key'),
                        _str(p['ssh_public_key'], 'provisioning.ssh_public_key', SSH_PUB_RE),
                        _cidr(p['source_network'], 'provisioning.source_network'))
    df = _obj(d['defaults'], 'defaults', {'storage', 'image'}, {'bridge', 'timezone'})
    defaults = Defaults(_str(df['storage'], 'defaults.storage', STORAGE_RE),
                        _str(df['bridge'], 'defaults.bridge', BRIDGE_RE) if 'bridge' in df else None,
                        _str(df['image'], 'defaults.image', IMAGE_RE),
                        _str(df['timezone'], 'defaults.timezone', TIMEZONE_RE) if 'timezone' in df else None)
    workstations = [_workstation(w, i, defaults.bridge, prov.source_network)
                    for i, w in enumerate(_list(d['workstations'], 'workstations', 1, 64))]
    sources = {}
    raw_sources = d.get('bookmark_sources', {})
    if not isinstance(raw_sources, dict):
        raise ConfigError('bookmark_sources: expected an object')
    for name, value in raw_sources.items():
        sw = f'bookmark_sources.{name}'
        if not SOURCE_RE.fullmatch(name):
            raise ConfigError(f'{sw}: name like "opstend-apps"')
        o = _obj(value, sw, {'kind', 'url', 'tls_fingerprint', 'username', 'password'})
        if o['kind'] != 'opstend-publications':
            raise ConfigError(f'{sw}.kind: expected "opstend-publications"')
        url = _str(o['url'], f'{sw}.url')
        if not re.fullmatch(r'https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?', url):
            raise ConfigError(f'{sw}.url: expected https://host[:port]')
        sources[name] = BookmarkSource(url, _str(o['tls_fingerprint'], f'{sw}.tls_fingerprint', FINGERPRINT_RE).upper(),
                                       _str(o['username'], f'{sw}.username', USER_RE_SOURCE), _secret(o['password'], f'{sw}.password'))
    for w in workstations:
        for app in w.apps:
            for ref in chrome_sources(app):
                if ref not in sources:
                    raise ConfigError(f'{w.name}.apps[{app["id"]}]: bookmark source {ref} is not in bookmark_sources')
    reader = _reader(d['backup_reader']) if d.get('backup_reader') is not None else None
    if reader is None and any(w.repository for w in workstations):
        raise ConfigError('backup_reader: a backup repository needs the reader VM')
    if reader is not None:
        if any(reader.vmid in (w.vmid, w.holder_vmid) for w in workstations):
            raise ConfigError('backup_reader.vmid: belongs to a workstation or its holder VM')
        if any(reader.ip.split('/')[0] == i.ip.split('/')[0] for w in workstations for i in w.interfaces if i.ip):
            raise ConfigError('backup_reader.ip: belongs to a workstation')
    macs = [i.mac for w in workstations for i in w.interfaces if i.mac]
    if len(set(macs)) != len(macs):
        raise ConfigError('workstations: MAC addresses must be unique')
    for attr in ('name', 'vmid'):
        values = [getattr(w, attr) for w in workstations]
        if len(set(values)) != len(values):
            raise ConfigError(f'workstations: {attr} must be unique')
    if proxmox.host_channel is None and any(w.usb.host_devices for w in workstations):
        raise ConfigError('proxmox.host_channel: required for usb.host_devices (Proxmox lets only root pass host USB)')
    if proxmox.host_channel is None and any(w.gpu.profile == 'venus' for w in workstations):
        raise ConfigError('proxmox.host_channel: required for gpu profile venus (Proxmox lets only root set it)')
    display = None
    if d.get('host_display') is not None:
        h = _obj(d['host_display'], 'host_display', {'workstation', 'connectors'}, {'resolution', 'fps', 'mode'})
        if proxmox.host_channel is None:
            raise ConfigError('host_display: needs proxmox.host_channel')
        name = _str(h['workstation'], 'host_display.workstation')
        target = next((w for w in workstations if w.name == name), None)
        if target is None:
            raise ConfigError('host_display.workstation: not one of the configured workstations')
        mode = _str(h.get('mode', 'stream'), 'host_display.mode')
        if mode not in DISPLAY_MODES:
            raise ConfigError(f'host_display.mode: expected one of {", ".join(DISPLAY_MODES)}')
        if mode == 'stream' and not target.stream.enabled:
            raise ConfigError('host_display.workstation: mode stream needs stream enabled on that workstation')
        connectors = [_str(c, 'host_display.connectors', CONNECTOR_RE) for c in _list(h['connectors'], 'host_display.connectors', 1, 4)]
        if len(set(connectors)) != len(connectors):
            raise ConfigError('host_display.connectors: must be unique')
        display = HostDisplay(name, connectors,
                              _str(h.get('resolution', '1920x1080'), 'host_display.resolution', RESOLUTION_RE),
                              _int(h.get('fps', 60), 'host_display.fps', 30, 144), mode)
    return Config(
        environment=_str(d['environment'], 'environment', NAME_RE),
        proxmox=proxmox,
        provisioning=prov,
        defaults=defaults,
        workstations=workstations,
        host_display=display,
        gtt_margin_mib=_int(d.get('gtt_margin_mib', 4096), 'gtt_margin_mib', 0, 65536),
        mem_margin_mib=_int(d.get('mem_margin_mib', 4096), 'mem_margin_mib', 0, 65536),
        backup_reader=reader,
        openbao=bao,
        bookmark_sources=sources,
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

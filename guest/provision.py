#!/usr/bin/env python3
"""Set up a workstation guest (Ubuntu 26.04). Run as root; reads one JSON document on stdin.

    provision.py apply                 set up users, GPU console, browser sessions, Sunshine, firewall,
                                       software, mood, TV session, USB/IP, ambilight, CEC (as the document says)
    provision.py mood                  change the mood now (mood document on stdin), in running sessions too
    provision.py dynamic NAME          store a dynamic bookmark list (JSON on stdin) and render Chrome's policy
    provision.py health                report what runs (JSON)
    provision.py sunshine-accept NAME       accept the pending Moonlight pairing (PIN on stdin)
    provision.py sunshine-forget NAME       unpair every Sunshine client called NAME

Idempotent: files are rewritten only when their content changes. Secrets (passwords, TLS
key) arrive on stdin and are handed to tools on stdin, never as arguments.
WS_GUEST_ROOT and WS_GUEST_DRYRUN=1 (with WS_GUEST_CMDLOG) are for tests.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import pwd
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apps as appslib  # noqa: E402
import bundles  # noqa: E402
import library as liblib  # noqa: E402
import mood as moodlib  # noqa: E402
import volumes as vollib  # noqa: E402
import themes as themelib  # noqa: E402  (the package guest/themes)

ROOT = os.environ.get('WS_GUEST_ROOT', '')
DRYRUN = os.environ.get('WS_GUEST_DRYRUN') == '1'
CMDLOG = os.environ.get('WS_GUEST_CMDLOG')
SUNSHINE_WAIT = 120.0  # seconds for Sunshine to start and for Moonlight to ask for pairing
SUNSHINE_UNIT = 'app-dev.lizardbyte.app.Sunshine.service'  # the package's user unit; 'sunshine.service' is only an alias once enabled

PACKAGES = ('xfce4', 'xfce4-terminal', 'xfce4-goodies', 'dbus-x11', 'lightdm', 'lightdm-gtk-greeter', 'xserver-xorg-core',
            'xserver-xorg-input-libinput', 'mesa-utils', 'mesa-utils-bin', 'vulkan-tools', 'mesa-vulkan-drivers',
            'pipewire', 'pipewire-pulse', 'wireplumber', 'nftables', 'qemu-guest-agent', 'openssl', 'curl',
            'ca-certificates', 'ssl-cert', 'git', 'rsync', 'acl', 'e2fsprogs', 'wmctrl', 'x11-xserver-utils',
            'x11-utils', 'libnotify-bin', 'needrestart')
PINS = {
    'kasmvnc': {
        'version': '1.5.2',
        'url': 'https://github.com/kasmtech/KasmVNC/releases/download/v1.5.2/kasmvncserver_ubuntu_resolute_1.5.2_amd64.deb',
        'sha256': 'caaae8b563570cabed436914187b961f7b563f9e4473e3bb3b09d99e0fd3348d',
        'package': 'kasmvncserver',
    },
    'sunshine': {
        'version': '2026.914.233613',
        'url': 'https://github.com/LizardByte/Sunshine/releases/download/v2026.914.233613/'
               'sunshine_2026.914.233613-1+ubuntu26.04_amd64.deb',
        'sha256': 'b8a8ceeeb2b3f30a18a994ad268c94e0c91170f33a864c7aad31eed927ad7d47',
        'package': 'sunshine',
    },
}
USER_RE = re.compile(r'^[a-z_][a-z0-9_-]{0,30}$')
KASM_BASE_DISPLAY, KASM_BASE_PORT = 10, 8443
# KasmVNC sends H.264 (software, WebCodecs) only when it finds the FFmpeg libraries; it loads them
# by their plain names, so the links without a version are made too.
H264_PACKAGES = ('libavcodec62', 'libavformat62', 'libavutil60', 'libswscale9')
H264_LIBS = ('avcodec', 'avformat', 'avutil', 'swscale')
LIB_DIR = '/usr/lib/x86_64-linux-gnu'
# Browser stream profiles: frames per second and the H.264 quality value of KasmVNC's client (lower is
# smaller; 20 gives about 3 Mbit/s at 30 fps). Measured against the client's default of 24 fps.
KASM_WWW, KASM_WWW_COPY = '/usr/share/kasmvnc/www', '/etc/workstation/kasm-www'
STREAM_PROFILES = {'lan': (60, 20), 'wan': (30, 20), 'mobile': (30, 15)}
BROWSER_QUALITIES = ('off',) + tuple(STREAM_PROFILES)
# what the browser desktop does on a phone: nothing, finger controls, or the desktop takes the phone's shape
BROWSER_PHONE = ('off', 'controls', 'format')
# x264 speed presets, fastest first: there is no video encoder on the virtual GPU. The defaults are Sunshine's own.
ENCODER_PRESETS = ('ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium')
ENCODER_PRESET, ENCODER_THREADS = 'superfast', 2
SUNSHINE_TCP = (47984, 47989, 48010)
SUNSHINE_UDP = ('47998-48000', '48002', '48010')
TLS_DIR = '/etc/workstation/tls'
GATE_CONF = '/etc/workstation/gate/Caddyfile'
SIGN_IN_PATH_RE = re.compile(r'/[A-Za-z0-9._~/-]{0,200}')
SIGN_IN_HOST_RE = re.compile(r'[A-Za-z0-9.-]{1,253}')
SIGN_IN_HEADER_RE = re.compile(r'X-[A-Za-z0-9-]{1,60}')
LIB = '/usr/local/lib/workstation'
# Several people may hold the GPU console (one at a time). Sunshine's pairing, certificate and
# credentials then live in one place that belongs to the current holder, so Moonlight stays paired.
SUNSHINE_SHARED = '/var/lib/workstation/sunshine'
CONSOLE_USERS = '/etc/workstation/console-users'
CONSOLE_STATE = '/var/lib/workstation/console-user'
CONSOLE_SWITCH = '/usr/local/sbin/ws-console-switch'
LIGHTDM_CONF = '/etc/lightdm/lightdm.conf.d/50-workstation.conf'
TV_SESSION = 'workstation-tv'
TV_APPS = ('jellyfin', 'youtube', 'netflix', 'prime-video', 'crunchyroll', 'spotify', 'dolphin')
HYPERHDR = {
    'key_url': 'https://awawa-dev.github.io/hyperhdr.public.apt.gpg.key',
    'key_sha256': 'b471162d3a23d3ed45c181e0c946f8aa216ca752c22ff7ff421e4afcb89be533',
    'repo': 'https://awawa-dev.github.io',
}
WORKSPACE_GID = 2500
GROUPS = 'render,video,ssl-cert'
# /dev/input/event* and /dev/uinput belong to this group: a member reads every keyboard of the GPU
# console (and Moonlight's) and can type into it. Only people who may hold the console need it.
INPUT_GROUP = 'input'


class Invalid(ValueError):
    pass


class Unpredictable(RuntimeError):
    """The preview cannot tell what a setup would do."""


# A list while previewing (then nothing is written and nothing changed): the units a setup would restart.
PREVIEW: list[str] | None = None


def _previewed(argv: list[str]) -> bool:
    """True for a command that only reads, which the preview runs too. A command that changes is noted (a
    restart) or left out; one that is neither listed here ends the preview."""
    command = argv[4:] if argv[:2] == ['runuser', '-u'] else argv
    name, rest = command[0], command[1:]
    if name == 'systemctl' and rest:
        if rest[0] in ('is-active', 'is-enabled'):
            return True
        if rest[0] in ('restart', 'try-restart', 'stop') or (rest[0] == 'disable' and '--now' in rest):
            PREVIEW.extend(x for x in rest[1:] if not x.startswith('-'))
            return False
        if rest[0] in ('enable', 'disable', 'start', 'daemon-reload', 'set-default'):
            return False
    if name == 'findmnt':
        return True
    if name in ('chown', 'chmod', 'kasmvncpasswd') or command[:2] in (['loginctl', 'enable-linger'], ['openssl', 'req']):
        return False
    raise Unpredictable(f'a command the preview does not know: {" ".join(command[:3])}')


def p(path: str) -> Path:
    return Path(ROOT + path)


def run(argv: list[str], stdin: str | None = None, check: bool = True, user: str | None = None) -> str:
    if user is not None:
        argv = ['runuser', '-u', user, '--'] + argv
    if PREVIEW is not None and not _previewed(argv):
        return ''
    if DRYRUN:
        if CMDLOG:
            with open(CMDLOG, 'a') as f:
                f.write(json.dumps({'argv': argv, 'stdin': stdin}) + '\n')
        return ''
    proc = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                          env=dict(os.environ, DEBIAN_FRONTEND='noninteractive'))
    if check and proc.returncode != 0:
        raise RuntimeError(f'{argv[0]} failed ({proc.returncode}): {proc.stderr.strip()[-400:]}')
    return proc.stdout


def write(path: str, content: str, mode: int = 0o644, owner: str | None = None) -> bool:
    """Write when the content differs; return True when something changed."""
    if owner is not None:
        return _write_owned(path, content, mode, owner)
    target = p(path)
    if PREVIEW is None:
        target.parent.mkdir(parents=True, exist_ok=True)
    changed = not target.exists() or target.read_text() != content
    if changed and PREVIEW is None:
        tmp = target.with_name(target.name + '.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, 'w') as f:
            f.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    return changed


def _chown(fd: int, owner: str, shown: str) -> None:
    if DRYRUN:
        run(['chown', f'{owner}:{owner}', shown])  # logged only
        return
    pw = pwd.getpwnam(owner)
    os.fchown(fd, pw.pw_uid, pw.pw_gid)


def _open_parent(path: str, owner: str, create: bool) -> tuple[int | None, str]:
    """Open the directory holding path, walking down from the owner's home without following links.

    Every directory below the home is opened with O_NOFOLLOW relative to its parent, so a
    symbolic link (e.g. ~/.vnc -> /etc) is refused rather than followed, and cannot be swapped
    in between a check and the use. Directories created here belong to the user. Returns
    (None, name) when create is False and a directory is missing.
    """
    base = home(owner)
    rel = Path(path).relative_to(base)
    if DRYRUN:
        p(base).mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(p(base), flags)
    shown = base
    try:
        for part in rel.parts[:-1]:
            shown = f'{shown}/{part}'
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                nfd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                os.close(fd)
                return None, rel.parts[-1]
            except OSError as exc:
                raise RuntimeError(f'refusing to use {shown}: it is a symbolic link or not a directory') from exc
            os.close(fd)
            fd = nfd
            if create:
                _chown(fd, owner, shown)  # repairs directories an earlier run created as root
    except BaseException:
        os.close(fd)
        raise
    return fd, rel.parts[-1]


def _write_owned(path: str, content: str, mode: int, owner: str) -> bool:
    """Write a file in a user's home as root without following anything the user may have linked."""
    fd, name = _open_parent(path, owner, create=PREVIEW is None)
    if fd is None:
        return True  # preview: not there yet
    try:
        try:
            old = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(old) as f:
                changed = f.read() != content
        except FileNotFoundError:
            changed = True
        except OSError as exc:
            raise RuntimeError(f'refusing to write {path}: it is a symbolic link or unreadable') from exc
        if PREVIEW is not None:
            return changed
        if changed:
            tmp = name + '.tmp'
            try:
                os.unlink(tmp, dir_fd=fd)  # removes a planted link itself, never its target
            except FileNotFoundError:
                pass
            tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
            with os.fdopen(tfd, 'w') as f:
                f.write(content)
                os.fchmod(tfd, mode)
                _chown(tfd, owner, path)
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        else:
            ofd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                _chown(ofd, owner, path)
            finally:
                os.close(ofd)
        return changed
    finally:
        os.close(fd)


def read_owned(path: str, owner: str) -> str | None:
    """Read a file in a user's home without following links; None when it does not exist."""
    fd, name = _open_parent(path, owner, create=False)
    if fd is None:
        return None
    try:
        try:
            ofd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RuntimeError(f'refusing to read {path}: it is a symbolic link') from exc
        with os.fdopen(ofd) as f:
            return f.read(4_000_000)
    finally:
        os.close(fd)


def remove_owned(path: str, owner: str, only_if: str | None = None, only_sha256: str | None = None) -> bool:
    """Remove a file this service wrote in a user's home (only when it still reads only_if / has that hash, if given)."""
    fd, name = _open_parent(path, owner, create=False)
    if fd is None:
        return False
    try:
        if only_if is not None or only_sha256 is not None:
            try:
                ofd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return False
            except OSError:
                return False  # a link or unreadable: not ours, leave it
            with os.fdopen(ofd) as f:
                text = f.read()
            if only_if is not None and text != only_if:
                return False
            if only_sha256 is not None and hashlib.sha256(text.encode()).hexdigest() != only_sha256:
                return False
        try:
            if PREVIEW is not None:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                return True
            os.unlink(name, dir_fd=fd)  # unlink never follows a link
        except FileNotFoundError:
            return False
        return True
    finally:
        os.close(fd)


def user_exists(name: str) -> bool:
    if DRYRUN:
        return False
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def home(name: str) -> str:
    return f'/home/{name}'


# --- validation -----------------------------------------------------------------------

def validate(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise Invalid('document must be an object')
    users = doc.get('users')
    if not isinstance(users, list) or not users:
        raise Invalid('users missing')
    for u in users:
        if not isinstance(u, dict) or not USER_RE.fullmatch(str(u.get('name', ''))) or u['name'] in ('root', 'wsadmin'):
            raise Invalid('bad user name')
        if not isinstance(u.get('password'), str) or not u['password'] or '\n' in u['password'] or ':' in u['name']:
            raise Invalid(f'bad password for {u["name"]}')
        try:
            u['desktop'] = themelib.resolve(u.get('desktop'), f'users.{u["name"]}.desktop')
        except themelib.Invalid as exc:
            raise Invalid(str(exc)) from None
    ipaddress.ip_address(doc['address'])
    for part in ('browser', 'stream'):
        for net in doc[part].get('allowed_networks', []):
            ipaddress.ip_network(net, strict=True)
    ipaddress.ip_network(doc['source_network'], strict=True)
    if doc['stream'].setdefault('encoder_preset', ENCODER_PRESET) not in ENCODER_PRESETS:
        raise Invalid('bad stream encoder preset')
    threads = doc['stream'].setdefault('encoder_threads', ENCODER_THREADS)
    if type(threads) is not int or not 1 <= threads <= 16:
        raise Invalid('bad stream encoder threads')
    sign_in = doc['browser'].setdefault('sign_in', None)
    if sign_in is not None:
        url = urllib.parse.urlsplit(str(sign_in.get('check', '')))
        if (url.scheme != 'https' or not SIGN_IN_HOST_RE.fullmatch(url.hostname or '') or url.username or url.query
                or url.fragment or not SIGN_IN_PATH_RE.fullmatch(url.path)):
            raise Invalid('browser.sign_in.check: expected https://host[:port]/path')
        if not SIGN_IN_HEADER_RE.fullmatch(str(sign_in.get('user_header', ''))):
            raise Invalid('browser.sign_in.user_header: expected a header X-...')
    tz = doc.get('timezone')
    if tz is not None and not (isinstance(tz, str) and re.fullmatch(r'UTC|[A-Z][A-Za-z_-]{1,30}(/[A-Z][A-Za-z0-9_+-]{1,30}){1,2}', tz)):
        raise Invalid('timezone: expected an IANA name like Europe/Berlin')
    if not re.fullmatch(r'[0-9]{3,4}x[0-9]{3,4}', str(doc.get('console_resolution', '1920x1080'))):
        raise Invalid('bad console resolution')
    screens = int(doc.get('screens', 1))
    if not 1 <= screens <= 4:
        raise Invalid('screens out of range')
    if doc.setdefault('session', 'desktop') not in ('desktop', 'tv'):
        raise Invalid('bad session')
    if not isinstance(doc.setdefault('bundles', []), list) or not set(doc['bundles']) <= set(bundles.APT):
        raise Invalid('bad bundles')
    try:
        doc['apps'] = appslib.validate(doc.get('apps', []), [u['name'] for u in users])
    except appslib.Invalid as exc:
        raise Invalid(str(exc)) from None
    if doc.get('mood') is not None:
        doc['mood'] = moodlib.validate(doc['mood'])
    if doc.setdefault('usb_remote', 'off') not in ('off', 'usbip'):
        raise Invalid('bad usb_remote')
    tv = doc.setdefault('tv', None)
    if tv is not None and (not set(tv.get('apps', [])) <= set(TV_APPS) or (tv.get('jellyfin_url') is not None and not re.fullmatch(
            r'https?://[A-Za-z0-9.:\[\]-]+(/[A-Za-z0-9._~/-]*)?', str(tv['jellyfin_url'])))):
        raise Invalid('bad tv settings')
    amb = doc.setdefault('ambilight', None)
    if amb is not None:
        ipaddress.ip_address(amb['wled'])
        if not 1 <= int(amb['port']) <= 65535 or not 0 <= float(amb['bottom_gap']) < 0.9 or not all(
                e['side'] in ('top', 'right', 'bottom', 'left') and 1 <= int(e['count']) <= 1000 and e['direction'] in
                ('left_to_right', 'right_to_left', 'top_to_bottom', 'bottom_to_top') for e in amb['edges']):
            raise Invalid('bad ambilight settings')
    doc['cec'] = bool(doc.get('cec', False))
    egress = doc.setdefault('egress', {})
    for entry in egress.get('blocked', []):
        ipaddress.ip_network(entry['to'])
        if not all(type(x) is int and 1 <= x <= 65535 for x in entry.get('ports', [])):
            raise Invalid('egress: bad port')
    if not all(USER_RE.fullmatch(str(x)) for x in egress.get('users', [])):
        raise Invalid('egress: bad user name')
    days = doc.setdefault('restart_force_days', 0)
    if type(days) is not int or not 0 <= days <= 365:
        raise Invalid('restart_force_days: expected 0 to 365')
    if not isinstance(doc.setdefault('crash_dumps', False), bool):
        raise Invalid('crash_dumps: expected true or false')
    if not isinstance(doc.setdefault('reverse_path_filter', False), bool):
        raise Invalid('reverse_path_filter: expected true or false')
    for dev, networks in doc.setdefault('routes', {}).items():
        if not re.fullmatch(r'eth[0-7]', dev):
            raise Invalid('routes: bad interface')
        for network in networks:
            ipaddress.ip_network(network)
    doc['browser'].setdefault('mirror_console', False)
    names = {u['name'] for u in users}
    doc['console_users'] = list(doc.get('console_users') or [])
    doc['follow_console'] = bool(doc.get('follow_console', False))
    doc['one_desktop'] = bool(doc.get('one_desktop', False))
    if not set(doc['console_users']) <= names or not all(re.fullmatch(r'[a-z_][a-z0-9_-]{0,30}', n) for n in doc['console_users']):
        raise Invalid('console_users: expected names of users')
    try:
        vollib.validate(doc)
    except vollib.Invalid as exc:
        raise Invalid(str(exc)) from None
    if doc['browser'].setdefault('quality', 'wan') not in BROWSER_QUALITIES:
        raise Invalid('bad browser quality')
    if doc['browser'].setdefault('phone', 'controls') not in BROWSER_PHONE:
        raise Invalid('bad browser phone mode')
    if doc['browser']['phone'] == 'format' and (doc['session'] == 'tv' or doc['browser']['quality'] == 'off'):
        raise Invalid('browser.phone format needs a desktop session and a browser quality')
    return doc


# --- steps ----------------------------------------------------------------------------

def open_url(url: str):
    """Some download networks refuse Python's default client name; say who asks."""
    return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'workstation-provisioning/1.0'}),
                                  timeout=120)  # noqa: S310 (fixed https URL)


def fetch_checked(url: str, sha256: str, target: str) -> None:
    """Download to a file, hashing on the way (a large package does not have to fit in memory), keep it only when
    the checksum is the expected one."""
    if DRYRUN:
        run(['download', url, target])
        return
    p(target).parent.mkdir(parents=True, exist_ok=True)
    tmp = p(target).with_name(p(target).name + '.part')
    digest = hashlib.sha256()
    with open_url(url) as resp, open(tmp, 'wb') as out:
        while chunk := resp.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != sha256:
        tmp.unlink()
        raise RuntimeError(f'{url} has checksum {digest.hexdigest()}, expected {sha256}')
    os.replace(tmp, p(target))


def set_timezone(tz: str | None) -> None:
    """Show the time where the host is (the TV clock, the panel clock)."""
    if tz is None:
        return
    if not DRYRUN and not Path('/usr/share/zoneinfo', tz).is_file():
        raise Invalid(f'timezone: {tz} is not known to the guest')
    current = '' if DRYRUN else run(['timedatectl', 'show', '-p', 'Timezone', '--value'], check=False).strip()
    if current != tz:
        run(['timedatectl', 'set-timezone', tz])


def link_h264_libs() -> None:
    for name in H264_LIBS:
        link = Path(LIB_DIR, f'lib{name}.so')
        versions = sorted(Path(LIB_DIR).glob(f'lib{name}.so.[0-9]*'), key=lambda f: len(f.name))
        if versions and not link.exists():
            link.symlink_to(versions[0].name)


def install_packages(doc: dict | None = None) -> None:
    doc = doc or {'bundles': [], 'session': 'desktop', 'usb_remote': 'off', 'cec': False, 'ambilight': None}
    extra, flatpaks = bundles.selection(doc['bundles'], doc['session'], doc['usb_remote'] == 'usbip', doc['cec'])
    if flatpaks:
        extra = extra + ['flatpak']
    if doc.get('ambilight') is not None:
        fetch_checked(HYPERHDR['key_url'], HYPERHDR['key_sha256'], '/usr/share/keyrings/hyperhdr.asc')
        codename = 'resolute' if DRYRUN else run(['lsb_release', '-cs']).strip()
        write('/etc/apt/sources.list.d/hyperhdr.list',
              f'deb [signed-by=/usr/share/keyrings/hyperhdr.asc] {HYPERHDR["repo"]} {codename} main\n')
        extra = extra + ['hyperhdr']
    if theme_users(doc):
        extra = extra + [x for x in themelib.apt(list(theme_users(doc).values())) if x not in extra]
    if (doc.get('browser') or {}).get('sign_in'):
        extra = extra + ['caddy']
    if (doc.get('browser') or {}).get('quality', 'wan') != 'off':
        extra = extra + list(H264_PACKAGES)
    if (doc.get('browser') or {}).get('enabled') and doc['browser'].get('phone') == 'format':
        extra = extra + [x for x in ('python3-gi', 'python3-gi-cairo', 'gir1.2-gtk-3.0') if x not in extra]  # phone_home.py
    app_specs = doc.get('apps') or []
    for spec in app_specs:
        repo = spec['apt_repo']
        if repo:
            key = f'/usr/share/keyrings/ws-{repo["name"]}.asc'
            fetch_checked(repo['key_url'], repo['key_sha256'], key)
            arch = f'arch={repo["arch"]} ' if repo.get('arch') else ''
            write(f'/etc/apt/sources.list.d/ws-{repo["name"]}.list',
                  f'deb [{arch}signed-by={key}] {repo["uri"]} {repo["suite"]} {repo["components"]}\n')
        extra = extra + spec['apt']
        flatpaks = flatpaks + spec['flatpak']
    if (flatpaks or any(spec['needs_flatpak'] for spec in app_specs)) and 'flatpak' not in extra:
        extra = extra + ['flatpak']
    flatpaks = list(dict.fromkeys(flatpaks))
    run(['apt-get', 'update', '-q'])
    run(['apt-get', 'install', '-y', '-q', *PACKAGES, *extra])
    if (doc.get('browser') or {}).get('quality', 'wan') != 'off' and not DRYRUN:
        link_h264_libs()
    if doc['usb_remote'] == 'usbip':
        kernel = run(['uname', '-r']).strip()
        if kernel:
            run(['apt-get', 'install', '-y', '-q', f'linux-tools-{kernel}'])
    if flatpaks or any(spec['needs_flatpak'] for spec in app_specs):
        fetch_checked(bundles.FLATHUB['url'], bundles.FLATHUB['sha256'], '/var/cache/workstation/flathub.flatpakrepo')
        run(['flatpak', 'remote-add', '--system', '--if-not-exists', 'flathub', '/var/cache/workstation/flathub.flatpakrepo'])
        if flatpaks:
            run(['flatpak', 'install', '--system', '-y', '--noninteractive', 'flathub', *flatpaks])
    cache = '/var/cache/workstation'
    p(cache).mkdir(parents=True, exist_ok=True)
    for spec in app_specs:
        if spec['deb']:
            deb = spec['deb']
            installed = '' if DRYRUN else run(['dpkg-query', '-W', '-f', '${Status}', deb['package']], check=False)
            if 'install ok installed' not in installed:
                fetch_checked(deb['url'], deb['sha256'], f'{cache}/{deb["package"]}.deb')
                run(['apt-get', 'install', '-y', '-q', f'{cache}/{deb["package"]}.deb'])
    install_binaries(app_specs)
    upgrade = [pkg for spec in app_specs if spec['update'] for pkg in spec['apt']]
    if upgrade:
        run(['apt-get', 'install', '-y', '-q', '--only-upgrade', *upgrade])
    for pin in PINS.values():
        installed = '' if DRYRUN else run(['dpkg-query', '-W', '-f', '${Version}', pin['package']], check=False)
        if installed.startswith(pin['version']):
            continue
        deb = f'{cache}/{pin["package"]}_{pin["version"]}.deb'
        if DRYRUN:
            run(['download', pin['url'], deb])
        else:
            with urllib.request.urlopen(pin['url'], timeout=120) as resp:  # noqa: S310 (fixed https URL)
                data = resp.read()
            digest = hashlib.sha256(data).hexdigest()
            if digest != pin['sha256']:
                raise RuntimeError(f'{pin["package"]} download has checksum {digest}, expected {pin["sha256"]}')
            p(deb).write_bytes(data)
        run(['apt-get', 'install', '-y', '-q', deb])
    run(['systemctl', 'enable', '--now', 'qemu-guest-agent.service'])


def install_binaries(app_specs: list[dict]) -> None:
    """Release binaries for everybody: checked by SHA-256, one member taken from a .tar.gz, replaced when the pin changed."""
    import io
    import tarfile
    for spec in app_specs:
        for item in spec['binary']:
            dest = f'{appslib.BIN_DIRS[item["dir"]]}/{item["name"]}'
            marker = f'/var/lib/workstation/apps/bin-{item["name"]}.sha256'
            if (DRYRUN or p(dest).exists()) and p(marker).exists() and p(marker).read_text().strip() == item['sha256']:
                continue
            if DRYRUN:
                run(['download', item['url'], dest])
                write(marker, item['sha256'] + '\n')
                continue
            with open_url(item['url']) as resp:
                data = resp.read()
            digest = hashlib.sha256(data).hexdigest()
            if digest != item['sha256']:
                raise RuntimeError(f'{item["url"]} has checksum {digest}, expected {item["sha256"]}')
            if item['member']:
                with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
                    info = tar.getmember(item['member'])
                    if not info.isreg():
                        raise RuntimeError(f'{item["member"]} in {item["url"]} is not a regular file')
                    data = tar.extractfile(info).read()
            p(dest).parent.mkdir(parents=True, exist_ok=True)
            tmp = p(dest).with_name(p(dest).name + '.new')
            tmp.write_bytes(data)
            tmp.chmod(0o755)
            os.replace(tmp, p(dest))
            write(marker, item['sha256'] + '\n')


APPS_STATE = '/var/lib/workstation/apps'
APPS_LOG = '/var/log/workstation/apps'
APP_HOOKS_DIR = '/etc/workstation/apps'


def ini_set(text: str, section: str, updates: dict[str, str]) -> str:
    """Set keys in one section of an INI text (Prism's config), keeping everything else."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == f'[{section}]'), None)
    if start is None:
        lines += ([''] if lines else []) + [f'[{section}]']
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('[')), len(lines))
    for key, value in updates.items():
        row = f'{key}={value}'
        at = next((i for i in range(start + 1, end) if lines[i].partition('=')[0].strip() == key), None)
        if at is None:
            lines.insert(end, row)
            end += 1
        else:
            lines[at] = row
    return '\n'.join(lines) + '\n'


def dynamic_lists() -> dict[str, list[dict]]:
    out = {}
    folder = p(appslib.DYNAMIC_DIR)
    for f in sorted(folder.glob('*.json')) if folder.exists() else []:
        try:
            out[f.stem] = appslib.validate_dynamic(json.loads(f.read_text()))
        except (ValueError, OSError):
            continue  # a broken list is ignored; the next refresh replaces it
    return out


def render_chrome(options: dict) -> bool:
    policy = appslib.chrome_policy(options, dynamic_lists())
    return write(appslib.CHROME_POLICY, json.dumps(policy, indent=2, sort_keys=True) + '\n')


def chrome_running(user: str) -> bool:
    """True while this user has a Chrome process; a profile is only written while Chrome is closed."""
    if DRYRUN:
        return os.environ.get('WS_GUEST_CHROME_RUNNING', '').split(',').count(user) > 0
    return subprocess.run(['pgrep', '-u', user, '-f', '/opt/google/chrome/chrome'], capture_output=True).returncode == 0


def group_members(options: dict) -> dict[str, list[str]]:
    """Members of the groups named by the sets: the guest's own groups plus the explicit `groups` option."""
    import grp
    out: dict[str, list[str]] = {g: list(m) for g, m in options.get('groups', {}).items()}
    for one in options.get('sets', []):
        for g in one['groups']:
            if not DRYRUN:
                try:
                    out[g] = sorted(set(out.get(g, [])) | set(grp.getgrnam(g).gr_mem))
                except KeyError:
                    pass
    return out


def render_profiles(spec: dict) -> dict[str, str]:
    """Bookmark sets into each user's Chrome profile, while Chrome is closed. Returns user -> state."""
    options, state = spec['options'], {}
    users = spec['users']  # also users without a set: folders of a removed set are taken out again
    members, dynamic = group_members(options), dynamic_lists()
    for user in users:
        wanted = appslib.sets_for_user(options, user, members)
        path = f'{home(user)}/{appslib.PROFILE_BOOKMARKS}'
        existing = read_owned(path, user)
        try:
            old = json.loads(existing) if existing else None
        except ValueError:
            old = None
        if existing and old is None:
            state[user] = 'skipped: the profile bookmarks file is not valid JSON'
            continue
        merged = appslib.merge_profile_bookmarks(old, wanted, dynamic)
        if merged is None:
            state[user] = 'unchanged'
        elif chrome_running(user):
            state[user] = 'pending: Chrome is open'
        else:
            write(path, json.dumps(merged, indent=3) + '\n', 0o600, owner=user)
            state[user] = 'written'
    return state


def app_log(app_id: str, text: str) -> None:
    if DRYRUN:
        return
    log = p(f'{APPS_LOG}/{app_id}.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'a') as f:
        f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}\n')


def run_step(spec: dict, index: int, step: dict, user: str | None) -> None:
    argv = step['run']
    env = dict(os.environ, WS_APP=spec['id'], WS_USER=user or '', WS_USERS=' '.join(spec['users']),
               DEBIAN_FRONTEND='noninteractive')
    if user is not None:
        argv = ['runuser', '-u', user, '--', 'env', f'HOME={home(user)}', f'WS_APP={spec["id"]}', f'WS_USER={user}'] + argv
    if DRYRUN:
        run(argv)
        return
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=step['timeout'],
                              cwd=home(user) if user else '/')
        code, out = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        code, out = -1, f'timed out after {step["timeout"]} s'
    except OSError as exc:
        code, out = -1, str(exc)
    app_log(spec['id'], f'step {index} {"as " + user if user else "as root"}: {argv[0]} -> {code}\n{out[-2000:]}')
    if code != 0:
        raise RuntimeError(f'app {spec["id"]}: setup step {index} failed ({code}): {out.strip()[-300:]}; '
                           f'log {APPS_LOG}/{spec["id"]}.log')


def setup_apps(doc: dict) -> None:
    """After the installs: each app's hook, then its setup steps, in the order of the document.

    A step with when=change runs again only when the app's definition (packages, steps, users, options)
    changed since its last success; when=always runs on every apply. Nothing runs after a failure."""
    for spec in doc.get('apps') or []:
        public = json.loads(json.dumps(spec))
        if spec['hook'] == 'opencode' and public['options'].get('gateway'):
            public['options']['gateway']['keys'] = sorted(public['options']['gateway']['keys'])  # users, never the keys
        digest = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()
        marker = f'{APPS_STATE}/{spec["id"]}.sha256'
        unchanged = p(marker).exists() and p(marker).read_text().strip() == digest
        if spec['hook'] == 'chrome':
            write(f'{APP_HOOKS_DIR}/{spec["id"]}.json', json.dumps({'users': spec['users'], 'options': spec['options']}, sort_keys=True) + '\n')
            render_chrome(spec['options'])
            for user, st in render_profiles(spec).items():
                app_log(spec['id'], f'bookmark sets for {user}: {st}')
        elif spec['hook'] == 'opencode':
            setup_opencode(spec)
        elif spec['hook'] == 'minecraft':
            updates = appslib.prism_config_updates(spec['options'])
            for user in spec['users']:
                cfg = f'{home(user)}/.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher/prismlauncher.cfg'
                old = p(cfg).read_text() if p(cfg).exists() else ''
                write(cfg, ini_set(old, 'General', updates), 0o644, owner=user)
                for inst in spec['options']['instances']:
                    setup_instance(user, inst, spec['options']['memory_mib'])
        if spec['launcher']:
            write(f'/usr/share/applications/ws-{spec["id"]}.desktop', appslib.desktop_entry(spec['id'], spec['launcher']))
        for i, step in enumerate(spec['setup']):
            if unchanged and step['when'] == 'change':
                continue
            for user in spec['users'] if step['as'] == 'user' else [None]:
                run_step(spec, i, step, user)
        write(marker, digest + '\n')
    setup_dock(doc)


PRISM_DATA = '.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher'


def stage_file(item: dict) -> str:
    """Make a checked copy of a mod or shader pack readable for the users; return its path."""
    if item['path']:
        if not DRYRUN:
            digest = hashlib.sha256(p(item['path']).read_bytes()).hexdigest()
            if digest != item['sha256']:
                raise RuntimeError(f'{item["path"]} has checksum {digest}, expected {item["sha256"]}')
        return item['path']
    target = f'/var/cache/workstation/files/{item["sha256"]}'
    if not p(target).exists():
        fetch_checked(item['url'], item['sha256'], target)
    p(target).chmod(0o644) if p(target).exists() else None
    return target


def place_file(user: str, src: str, dest: str, sha256: str) -> None:
    """Install a file into a user's home as that user; skip when it is already there unchanged."""
    have = run(['sha256sum', dest], user=user, check=False).split()[:1]
    if have != [sha256]:
        run(['install', '-D', '-m', '0644', src, dest], user=user)


def setup_instance(user: str, inst: dict, default_mem: int) -> None:
    """A Prism instance with loader, server, mods and shader packs. Prism installs the game, Java and
    loader on the first start; an existing instance keeps its own settings, only missing files are added."""
    folder = f'{home(user)}/{PRISM_DATA}/instances/{appslib.instance_slug(inst["name"])}'
    if not p(f'{folder}/instance.cfg').exists():
        for name, text in appslib.instance_files(inst, default_mem).items():
            write(f'{folder}/{name}', text, 0o644, owner=user)
    for kind, items in (('mods', inst['mods']), ('shaderpacks', inst['shaderpacks'])):
        for item in items:
            place_file(user, stage_file(item), f'{folder}/minecraft/{kind}/{item["filename"]}', item['sha256'])
    if inst['shader'] and not p(f'{folder}/minecraft/config/iris.properties').exists():
        write(f'{folder}/minecraft/config/iris.properties', appslib.iris_properties(inst['shader']), 0o644, owner=user)


def setup_dock(doc: dict) -> None:
    """App launchers in each user's bottom dock; runs on every apply (cheap, adds only what is missing)."""
    heal_docks(doc)  # first: launchers must not be added next to broken ones
    specs = [s for s in doc.get('apps') or [] if s['dock']]
    if not specs:
        return
    write(f'{LIB}/dock.py', (Path(__file__).resolve().parent / 'dock.py').read_text(), 0o755)
    for user in dict.fromkeys(u for s in specs for u in s['users']):
        files = [s['dock'] for s in specs if user in s['users']]
        if not DRYRUN and not p(f'{home(user)}/.config/xfce4').exists():
            continue  # the user never logged in: the panel does not exist yet; the next apply adds the launchers
        run(['python3', '-I', f'{LIB}/dock.py', 'add', *files], user=user, check=False)


def heal_docks(doc: dict) -> None:
    """A themed dock with launchers that lost their files is rebuilt, in every running session, also when
    this apply changes nothing of the theme."""
    for u in doc['users']:
        desktop = u.get('desktop')
        if not desktop or desktop.get('dock') is None:
            continue
        files = themelib.dock_files(desktop, _app_docks(doc, u['name']))
        envs = session_envs(u['name'])
        if files and envs:
            write(f'{LIB}/dock.py', (Path(__file__).resolve().parent / 'dock.py').read_text(), 0o755)
        for env in envs if files else []:
            run(['runuser', '-u', u['name'], '--', 'env', *[f'{k}={v}' for k, v in env.items()], f'HOME={home(u["name"])}',
                 'python3', '-I', f'{LIB}/dock.py', 'heal', *files], check=False)


def gateway_models(gw: dict, key: str) -> list[str]:
    """The model ids the gateway offers this key (asked now), or the configured list."""
    if gw['models']:
        return gw['models']
    if DRYRUN:
        return []
    ctx = ssl.create_default_context(cadata=gw['ca']) if gw['ca'] else ssl.create_default_context()
    req = urllib.request.Request(f'{gw["url"]}/v1/models', headers={'Authorization': f'Bearer {key}'})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=20) as resp:  # noqa: S310 (configured internal https URL)
            return sorted(m['id'] for m in json.loads(resp.read())['data'])[:100]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f'opencode: cannot read the model list from {gw["url"]} ({exc}); set gateway.models') from None


def setup_opencode(spec: dict) -> None:
    """OpenCode wired to the gateway for the users that hold a key: wrapper with the gateway's authority,
    one config per user (mode 0600, the key lives only there). Users without a key get nothing."""
    gw = spec['options'].get('gateway')
    ca = bool(gw and gw['ca'])
    if ca:
        write('/etc/workstation/ai/gateway-ca.pem', gw['ca'].strip() + '\n')
    write('/usr/local/bin/opencode', '#!/bin/sh\n# OpenCode; trusts the AI gateway\'s own authority (and nothing else) when one is set up.\n'
          + ('export NODE_EXTRA_CA_CERTS=/etc/workstation/ai/gateway-ca.pem\n' if ca else '')
          + 'exec /usr/local/lib/workstation/bin/opencode "$@"\n', 0o755)
    if not gw:
        return
    for user, key in gw['keys'].items():
        if user not in spec['users']:
            continue
        config = appslib.opencode_config(gw, key, gateway_models(gw, key))
        write(f'{home(user)}/.config/opencode/opencode.json', json.dumps(config, indent=2) + '\n', 0o600, owner=user)


def refresh_dynamic(name: str, items: object) -> dict:
    """Store a dynamic bookmark list (pushed from the host) and render Chrome's policy again."""
    if not appslib.DYNAMIC_ID_RE.fullmatch(name):
        raise Invalid('bad list name')
    try:
        clean = appslib.validate_dynamic(items)
    except appslib.Invalid as exc:
        raise Invalid(str(exc)) from None
    changed = write(f'{appslib.DYNAMIC_DIR}/{name}.json', json.dumps(clean, sort_keys=True) + '\n')
    cfg = p(f'{APP_HOOKS_DIR}/google-chrome.json')
    if cfg.exists():
        spec = json.loads(cfg.read_text())
        if 'options' not in spec:  # stored by an older version: options only, no users
            spec = {'users': [], 'options': spec}
        changed |= render_chrome(spec['options'])
        profiles = render_profiles(spec)
    return {'list': name, 'entries': len(clean), 'changed': changed, **({'profiles': profiles} if cfg.exists() else {})}


MIGRATE_UNITS = ('workstation-*', 'lightdm.service')


def find_disk(serial: str) -> str:
    if DRYRUN:
        return f'/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_{serial}'
    out = run(['lsblk', '-J', '-d', '-o', 'PATH,SERIAL'])
    dev = vollib.device_for(json.loads(out or '{}'), serial)
    if dev is None:
        raise RuntimeError(f'no disk with serial {serial} in the VM (is the volume attached?)')
    return dev


def has_data(mount: str) -> bool:
    """Whether the directory holds anything but lost+found (what is on the root disk below a mount point)."""
    d = p(mount)
    return d.is_dir() and any(e.name != 'lost+found' for e in d.iterdir())


READY_MARK = '.workstation-volume'  # written on a volume once its data is complete (copied and verified)


def migrate_into(staging: str, mount: str) -> dict:
    """Copy what is on the root disk at MOUNT to the volume mounted at STAGING and verify it; the old copy stays.

    Sessions are stopped while copying (files change otherwise) and started again afterwards."""
    units = [u.split()[0] for u in run(['systemctl', 'list-units', '--state=active', '--plain', '--no-legend', *MIGRATE_UNITS],
                                       check=False).splitlines() if u.split()]
    if mount == '/home':
        for line in run(['loginctl', 'list-users', '--no-legend'], check=False).splitlines():
            fields = line.split()
            if len(fields) >= 2 and int(fields[0]) >= 1000 and fields[1] != 'wsadmin':
                run(['loginctl', 'terminate-user', fields[1]], check=False)
    for unit in units:
        run(['systemctl', 'stop', unit], check=False)
    try:
        run(['rsync', '-aHAX', '--numeric-ids', '--exclude=/lost+found', f'{mount}/', f'{staging}/'])
        diff = run(['rsync', '-aHAXn', '--numeric-ids', '--delete', '--itemize-changes', '--exclude=/lost+found',
                    f'{mount}/', f'{staging}/']).strip()
        if diff:
            raise RuntimeError(f'the copy of {mount} on its volume differs after rsync; the volume is not used: {diff[:300]}')
    finally:
        for unit in units:
            run(['systemctl', 'start', unit], check=False)
    return {'migrated': True, 'old_copy': f'stays on the root disk below {mount} '
                                          f'(sudo mount --bind / /mnt && ls /mnt{mount}; delete it once the volume is confirmed)'}


def prepare_volume(dev: str, mount: str) -> dict:
    """Before the first mount: carry the root disk's data over to a new volume; for a volume that holds data
    already (a VM that was recreated) only bring the service user's home along, so SSH keeps working."""
    staging = '/mnt/ws-volume-new'
    p(staging).mkdir(parents=True, exist_ok=True)
    run(['mount', dev, staging])
    info: dict = {}
    try:
        ready = p(f'{staging}/{READY_MARK}').exists()
        if not ready and has_data(mount):
            info = migrate_into(staging, mount)
        elif ready and mount == '/home' and p('/home/wsadmin').is_dir():
            run(['install', '-d', '-o', 'wsadmin', '-g', 'wsadmin', '-m', '0750', f'{staging}/wsadmin'])
            run(['rsync', '-aHAX', '--numeric-ids', '/home/wsadmin/', f'{staging}/wsadmin/'])
            info = {'reattached': True}
        if not ready:
            write(f'{staging}/{READY_MARK}', 'complete\n')
            info.setdefault('new', True)
        else:
            info.setdefault('reattached', True)
    finally:
        run(['umount', staging], check=False)
    return info


def setup_volumes(doc: dict) -> dict:
    """Format (only an empty disk), label, mount and grow the data volumes."""
    out: dict = {}
    for name in doc.get('volumes') or []:
        serial, label, mount = vollib.VOLUMES[name]
        dev = find_disk(serial)
        fstype = run(['blkid', '-o', 'value', '-s', 'TYPE', dev], check=False).strip()
        if not fstype:
            run(['mkfs.ext4', '-q', '-L', label, '-m', '1', dev])
        elif fstype != 'ext4' or run(['blkid', '-o', 'value', '-s', 'LABEL', dev], check=False).strip() != label:
            raise RuntimeError(f'{dev} (volume {name}) holds a file system that is not ext4 with label {label}; not touched')
        info: dict = {'device': dev}
        mounted = bool(run(['findmnt', '-n', '-M', mount], check=False).strip())
        if not mounted:
            p(mount).mkdir(parents=True, exist_ok=True)
            info.update(prepare_volume(dev, mount))
            if name == 'library':
                # without its disk (nofail) nobody, root included, may fill the system disk under /library
                run(['chattr', '+i', mount])
        fstab = p('/etc/fstab')
        write('/etc/fstab', vollib.merge_fstab(fstab.read_text() if fstab.exists() else '', [name]))
        if not mounted:
            run(['mount', mount])
        run(['resize2fs', dev], check=False)  # online grow after the host enlarged the disk; no change otherwise
        write(f'/etc/workstation/volumes/{name}', f'{dev}\n')  # health checks the volumes that were set up
        out[name] = info
    return out


def point_at_library(doc: dict) -> dict:
    """Point each person's programs at /library where nothing gets hidden by it; returns what was done."""
    if 'library' not in (doc.get('volumes') or []):
        return {}
    write('/etc/profile.d/workstation-library.sh', liblib.PROFILE)
    write('/etc/systemd/user-environment-generators/60-workstation-library', liblib.GENERATOR, 0o755)
    out = {}
    for u in doc['users']:
        name, base = u['name'], home(u['name'])
        conf = [read_owned(f'{base}/.config/containers/{f}', name) for f in liblib.PODMAN_FILES]
        present = [c for c in conf if c is not None]
        if present and all(c.startswith(liblib.MARK) for c in present):
            podman = 'ours'
        elif present:
            podman = 'theirs'
        else:
            podman = 'data' if liblib.has_content(str(p(base)), liblib.PODMAN_STORAGE) else None
        env_path = f'/etc/workstation/library/{name}.env'
        before = liblib.parse_env(p(env_path).read_text() if p(env_path).exists() else None)
        env, files, out[name] = liblib.settings(
            name, hf=liblib.has_content(str(p(base)), liblib.ENV_PROGRAMS['huggingface'][0]),
            ollama=liblib.has_content(str(p(base)), liblib.ENV_PROGRAMS['ollama'][0]), podman=podman, before=before)
        write(env_path, ''.join(f'{k}={v}\n' for k, v in env.items()))
        for filename, content in files.items():
            _write_owned(f'{base}/.config/containers/{filename}', content, 0o644, name)
    return out


def workspace_gid() -> int:
    """The group id of an existing /workspace or /library/shared (a reattached volume), else the default."""
    for path in ('/workspace', '/library/shared'):
        try:
            gid = os.stat(p(path)).st_gid
        except OSError:
            continue
        if 1000 <= gid < 60000:
            return gid
    return WORKSPACE_GID


def setup_library(doc: dict) -> None:
    """/library/<user> belongs to the person, /library/shared to the workspace group (see docs/volumes.md)."""
    if 'library' not in (doc.get('volumes') or []):
        return
    group, shared = (doc.get('workspace') or {}).get('group', 'workspace'), '/library/shared'
    run(['groupadd', '-f', '-g', str(workspace_gid()), group])
    for u in [*(x['name'] for x in doc['users']), 'wsadmin']:
        run(['usermod', '-aG', group, u])
    for u in doc['users']:
        run(['install', '-d', '-o', u['name'], '-g', u['name'], '-m', '0750', f'/library/{u["name"]}'])
    run(['install', '-d', '-g', group, '-m', '2775', shared])
    run(['setfacl', '-m', f'g:{group}:rwx,d:u::rwx,d:g::rwx,d:g:{group}:rwx,d:o::r-x', shared])


def setup_workspace(doc: dict) -> dict:
    """A group-writable /workspace with default ACLs, and the configured git projects cloned into it."""
    ws = doc.get('workspace')
    if ws is None:
        return {}
    group, base = ws['group'], '/workspace'
    run(['groupadd', '-f', '-g', str(workspace_gid()), group])  # the id the volume's files already carry, else a fixed one
    for u in [*(x['name'] for x in doc['users']), 'wsadmin']:
        run(['usermod', '-aG', group, u])
    p(base).mkdir(parents=True, exist_ok=True)
    run(['chgrp', group, base])
    run(['chmod', '2775', base])
    run(['setfacl', '-m', f'g:{group}:rwx,d:u::rwx,d:g::rwx,d:g:{group}:rwx,d:o::r-x', base])
    # git refuses repositories of another owner; the shared projects belong to the group on purpose
    known = run(['git', 'config', '--system', '--get-all', 'safe.directory'], check=False).split()
    if f'{base}/*' not in known:
        run(['git', 'config', '--system', '--add', 'safe.directory', f'{base}/*'])
    results = {}
    for project in ws['projects']:
        dest = f'{base}/{project["path"]}'
        if p(dest).exists() and (p(dest) / '.git').exists():
            results[project['path']] = 'present'
            continue
        if has_data(dest):
            results[project['path']] = 'skipped: the directory exists and is not a git repository'
            continue
        parent = os.path.dirname(dest)
        run(['install', '-d', '-m', '2775', '-g', group, parent])
        try:
            run(['env', 'GIT_TERMINAL_PROMPT=0', 'git', '-c', 'core.sharedRepository=group', 'clone', '--quiet',
                 project['url'], dest])
        except RuntimeError as exc:
            run(['rm', '-rf', '--one-file-system', dest], check=False)
            results[project['path']] = f'failed: {exc}'[:300]
            continue
        run(['git', '-C', dest, 'config', 'core.sharedRepository', 'group'])
        run(['chgrp', '-R', group, dest])
        run(['chmod', '-R', 'g+rwX', dest])
        run(['find', dest, '-type', 'd', '-exec', 'chmod', 'g+s', '{}', '+'])
        run(['setfacl', '-R', '-m', f'g:{group}:rwx,d:g::rwx,d:g:{group}:rwx,d:o::r-x', dest])
        results[project['path']] = 'cloned'
    return results


def kept_ids(name: str) -> list[str]:
    """useradd options that give a user the uid and gid that own an existing home directory (a reattached volume),
    so the files stay theirs (/library/<user> if there is no home); nothing when there is no such directory or the ids are taken."""
    for path in (home(name), f'/library/{name}'):
        try:
            st = os.stat(p(path))
            break
        except OSError:
            continue
    else:
        return []
    if st.st_uid < 1000 or st.st_gid < 1000 or st.st_uid >= 60000 or st.st_gid >= 60000:
        return []
    if not DRYRUN:
        try:
            pwd.getpwuid(st.st_uid)
            return []
        except KeyError:
            pass
    try:
        run(['groupadd', '-g', str(st.st_gid), name])
    except RuntimeError:  # the group id or name is taken: take new ids rather than another group's
        return []
    return ['-u', str(st.st_uid), '-g', str(st.st_gid)]


def unix_group_members(group: str) -> set[str]:
    path = p('/etc/group')
    for line in path.read_text().splitlines() if path.exists() else []:
        parts = line.split(':')
        if len(parts) == 4 and parts[0] == group:
            return {m for m in parts[3].split(',') if m}
    return set()


def create_users(users: list[dict], holders: list[str]) -> None:
    """Console holders get the input group; anyone else loses it, so a browser-only person can
    neither read the console's keyboard nor type into it."""
    readers = unix_group_members(INPUT_GROUP)
    for u in users:
        groups = f'{GROUPS},{INPUT_GROUP}' if u['name'] in holders else GROUPS
        if user_exists(u['name']):
            run(['usermod', '-aG', groups, u['name']])
        else:
            run(['useradd', '--create-home', '--shell', '/bin/bash', '--groups', groups, *kept_ids(u['name']), u['name']])
        if u['name'] not in holders and u['name'] in readers:
            run(['gpasswd', '-d', u['name'], INPUT_GROUP])


def set_passwords(users: list[dict]) -> None:
    run(['chpasswd'], stdin=''.join(f'{u["name"]}:{u["password"]}\n' for u in users))


def console_only(commands: str) -> str:
    """Run commands only in the GPU console (display :0, which Xfce's autostart names :0.0), not in a browser session."""
    return f'case $DISPLAY in :0|:0.*) {commands};; esac'


def console_apps(holders: list[str]) -> str:
    """Moonlight's app list: one desktop per holder. Starting another person's entry hands the console over."""
    return json.dumps({'env': {'PATH': '$(PATH):$(HOME)/.local/bin'}, 'apps': [
        {'name': f'Desktop ({n})', 'prep-cmd': [{'do': f'sudo -n {CONSOLE_SWITCH} {n}', 'undo': ''}],
         'image-path': 'desktop.png'} for n in holders]}, indent=2) + '\n'


CONSOLE_SWITCH_SCRIPT = f"""#!/bin/sh
# written by the workstation service: a Moonlight desktop entry asks for the console (see provision.py console)
[ "$#" = 1 ] || exit 2
exec /usr/bin/python3 -B {LIB}/provision.py console "$1" --launch
"""
SUDOERS_CONSOLE = f"""# written by the workstation service: people who may hold the GPU console may hand it over
%ws-console ALL=(root) NOPASSWD: {CONSOLE_SWITCH} *
"""


CONSOLE_WATCH_SERVICE = f"""[Unit]
Description=Log the GPU console in again after a logout (workstation)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -B {LIB}/console_watch.py
"""
CONSOLE_WATCH_TIMER = """[Unit]
Description=Check that the GPU console has a session (workstation)

[Timer]
OnBootSec=90
OnUnitActiveSec=15
AccuracySec=1s

[Install]
WantedBy=timers.target
"""


def setup_console_watch(enabled: bool) -> None:
    """A streamed console must come back by itself after a logout; without a stream nobody needs it."""
    unit = '/etc/systemd/system/workstation-console-watch'
    if not enabled:
        run(['systemctl', 'disable', '--now', 'workstation-console-watch.timer'], check=False)
        for suffix in ('.timer', '.service'):
            if p(unit + suffix).exists() and not DRYRUN:
                p(unit + suffix).unlink()
        return
    install_lib()
    changed = write(unit + '.service', CONSOLE_WATCH_SERVICE)
    changed |= write(unit + '.timer', CONSOLE_WATCH_TIMER)
    if changed:
        run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', 'workstation-console-watch.timer'])


RESTARTS_UNIT = '/etc/systemd/system/workstation-restarts'
RESTARTS_SERVICE = f"""[Unit]
Description=Restart what an upgrade left running old code, when it costs nobody their work (workstation)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -B {LIB}/restarts.py check
"""
RESTARTS_TIMER = """[Unit]
Description=Look for services that wait for a restart (workstation)

[Timer]
OnBootSec=15min
OnUnitActiveSec=30min

[Install]
WantedBy=timers.target
"""


def leave_desktops_to_the_timer() -> None:
    """Before anything is installed: needrestart must not restart the desktops (restarts.py does that)."""
    import restarts
    write('/etc/needrestart/conf.d/50-workstation.conf', restarts.NEEDRESTART)


def setup_restarts(doc: dict) -> None:
    """Upgrades leave the desktops and the gate running; restarts.py restarts them at a fitting time."""
    install_lib()
    import restarts
    write('/etc/workstation/restarts.json', json.dumps({'force_days': doc.get('restart_force_days', 0)}))
    changed = write(RESTARTS_UNIT + '.service', RESTARTS_SERVICE)
    changed |= write(RESTARTS_UNIT + '.timer', RESTARTS_TIMER)
    if changed:
        run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', 'workstation-restarts.timer'])


def setup_console_switch(holders: list[str], follow: bool) -> None:
    """The root helper a Moonlight desktop entry calls (follow_console), and who may call it."""
    if not follow:
        for path in ('/etc/sudoers.d/workstation-console', CONSOLE_SWITCH):
            if p(path).exists() and not DRYRUN:
                p(path).unlink()
        return
    install_lib()  # the helper runs a root-owned copy of this program
    run(['groupadd', '-f', 'ws-console'])
    for name in holders:
        run(['usermod', '-aG', 'ws-console', name])
    write(CONSOLE_SWITCH, CONSOLE_SWITCH_SCRIPT, 0o755)
    write('/etc/sudoers.d/workstation-console.new', SUDOERS_CONSOLE, 0o440)
    run(['visudo', '-cf', '/etc/sudoers.d/workstation-console.new'])
    os.replace(p('/etc/sudoers.d/workstation-console.new'), p('/etc/sudoers.d/workstation-console'))


GRACE_SECONDS = 10  # what a person's programs get to close (or to save) before the session ends
CONSOLE_LOCK = '/run/workstation-console.lock'
SERVERINFO = 'http://127.0.0.1:47989/serverinfo'
STREAM_PORTS = '( sport >= :47998 and sport <= :48000 )'  # video, control and audio of a running stream
STREAM_AWAY_SECONDS = 600


def sunshine_busy(strict: bool = False) -> bool:
    """True while someone streams the console with Moonlight. strict: a Sunshine that runs but does not answer
    is an error instead of "nobody". Sunshine says it is busy for as long as the streamed app runs, also after
    the client only disconnected: whether one is still there is asked separately."""
    if DRYRUN:
        return p('/run/workstation-sunshine-busy').exists()
    try:
        with urllib.request.urlopen(SERVERINFO, timeout=3) as resp:
            text = resp.read().decode('utf-8', 'replace')
    except (OSError, ValueError) as exc:
        if strict and run(['pgrep', '-x', 'sunshine'], check=False).strip():
            raise RuntimeError(f'Sunshine runs but does not answer: {exc}') from None
        return False  # Sunshine is down: nobody streams
    m = re.search(r'<state>(\w+)</state>', text)
    return bool(m and m.group(1) == 'SUNSHINE_SERVER_BUSY') and stream_client_lately()


def stream_client_lately() -> bool:
    """A Moonlight client is connected, or left a short while ago (a network that drops for a moment must not
    hand the screen to someone else). What cannot be told counts as connected."""
    try:
        if run(['ss', '-Huan', STREAM_PORTS]).strip():  # Sunshine holds these only while a client is there
            return True
        last = run(['journalctl', '-b', '-q', '-o', 'short-unix', '_COMM=sunshine', '-g', 'CLIENT DISCONNECTED',
                    '--reverse', '-n', '1']).split()
        return time.time() - float(last[0]) < STREAM_AWAY_SECONDS
    except (RuntimeError, OSError, IndexError, ValueError):
        return True


def seat_session_id(name: str) -> str | None:
    """NAME's session on the console. A logged-out one that a leftover program keeps "closing" is none."""
    for line in run(['loginctl', 'list-sessions', '--no-legend'], check=False).splitlines():
        cols = line.split()
        if (len(cols) >= 4 and cols[2] == name and cols[3] == 'seat0'
                and session_state(cols[0]) != 'closing'):
            return cols[0]
    return None


LOGOUT_SECONDS = 5  # what the session itself gets to end after the logout request


def program_windows(as_user: list[str]) -> list[str]:
    """The windows of programs on the console (the panel and the desktop sit on no workspace: -1)."""
    lines = run([*as_user, 'wmctrl', '-l'], check=False).splitlines()
    return [c[0] for c in (ln.split() for ln in lines) if len(c) >= 2 and c[1] != '-1']


def end_console_session(name: str) -> None:
    """Close NAME's console session the way a person would. First every program window is closed like
    with its X button, so a program with unsaved work asks; the programs get GRACE_SECONDS for that.
    Then Xfce is told to log out, and only a session still there after that is ended."""
    sid = seat_session_id(name)
    if sid is None:
        return
    uid = run(['id', '-u', name], check=False).strip()
    as_user = ['timeout', '3', 'runuser', '-u', name, '--', 'env', 'DISPLAY=:0', f'XAUTHORITY={home(name)}/.Xauthority',
               f'XDG_RUNTIME_DIR=/run/user/{uid}', f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus']
    start = time.monotonic()
    for window in program_windows(as_user):
        run([*as_user, 'wmctrl', '-i', '-c', window], check=False)
    time.sleep(0.5)  # a save question opens
    while program_windows(as_user) and time.monotonic() < start + GRACE_SECONDS:
        time.sleep(0.5)
    # the logout command may wait for the session to end: the timeout keeps it from waiting for ever
    run([*as_user, 'xfce4-session-logout', '--logout', '--fast'], check=False)
    deadline = time.monotonic() + LOGOUT_SECONDS
    while time.monotonic() < deadline:
        if seat_session_id(name) is None:
            return
        time.sleep(0.5)
    run(['loginctl', 'terminate-session', sid], check=False)


def finish_switch(name: str, *, force: bool = False) -> dict:
    """The hand-over itself: end the old holder's session, move the shared Sunshine state, restart lightdm.
    The lock keeps the watchdog from seeing the gap as an outage."""
    import fcntl
    p(CONSOLE_LOCK).parent.mkdir(parents=True, exist_ok=True)
    with open(p(CONSOLE_LOCK), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        conf = p(LIGHTDM_CONF)
        text = conf.read_text() if conf.exists() else ''
        m = re.search(r'^autologin-user=(\S+)$', text, re.M)
        before = m.group(1) if m else None
        if before == name:
            return {'console': name, 'changed': False}
        if before:
            if not force and sunshine_busy():
                raise RuntimeError(f'{before} streams right now; end that stream first or use --force')
            end_console_session(before)
            # lingering keeps their services running: their Sunshine would keep the ports
            run(['systemctl', f'--machine={before}@', '--user', 'stop', SUNSHINE_UNIT], check=False)
        run(['chown', '-R', f'{name}:{name}', SUNSHINE_SHARED])
        write(LIGHTDM_CONF, re.sub(r'^autologin-user=\S+$', f'autologin-user={name}', text, flags=re.M))
        write(CONSOLE_STATE, f'{name}\n')
        run(['systemctl', 'restart', 'lightdm.service'])
    return {'console': name, 'changed': True, 'from': before}


def switch_console(name: str, launch: bool = False, force: bool = False) -> tuple[dict, int]:
    """Give the GPU console to NAME. While the holder streams with Moonlight another person is refused
    (force overrides). From a Moonlight entry (launch) the switch comes after the answer went out and the
    launch fails, so Sunshine drops it; connect again once the new session is up."""
    if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,30}', name):
        raise Invalid('bad user name')
    allowed = p(CONSOLE_USERS).read_text().split() if p(CONSOLE_USERS).exists() else []
    if name not in allowed:
        raise Invalid(f'{name} may not hold the console')
    if not launch:
        return finish_switch(name, force=force), 0
    conf = p(LIGHTDM_CONF)
    text = conf.read_text() if conf.exists() else ''
    m = re.search(r'^autologin-user=(\S+)$', text, re.M)
    before = m.group(1) if m else None
    if before == name:
        return {'console': name, 'changed': False}, 0
    if not force and before and sunshine_busy():
        raise RuntimeError(f'{before} streams right now; end that stream first or use --force')
    command = ['systemd-run', '--on-active=3', '--timer-property=AccuracySec=100ms', '--unit=ws-console-switch', 'python3', '-B', f'{LIB}/provision.py',
               'console-finish', name]
    if force:
        command.append('--force')
    run(command)
    return {'console': name, 'changed': True, 'from': before, 'note': 'connect again in about 20 seconds'}, 3


def is_browser_login(line: str) -> bool:
    """A KasmVNC log line for the page load of a signed-in person (static assets and refusals do not count)."""
    return bool(re.search(r'"GET /(index\.html)?(\?[^ ]*)? HTTP/1\.[01]" 200', line))


def browser_login(name: str) -> None:
    """A person opened their browser desktop: the console is theirs now (the latest login wins)."""
    try:
        result, _ = switch_console(name)
        print(f'browser login of {name}: {result}', flush=True)
    except RuntimeError as exc:
        print(f'browser login of {name}: {exc}', flush=True)  # the guard: that stream is not interrupted
    except Invalid as exc:
        print(f'browser login of {name}: {exc}', flush=True)


DESKTOP_WATCH_UNIT = f"""[Unit]
Description=The latest browser login takes the console (workstation)
After=lightdm.service

[Service]
ExecStart=/usr/bin/python3 -B {LIB}/desktop_watch.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""


def setup_phone_format(doc: dict, take_console: bool) -> None:
    """The flags the desktop watch reads; without the format, what a phone changed earlier goes back."""
    phone = doc['browser']['enabled'] and doc['browser'].get('phone') == 'format'
    for path, on in (('/etc/workstation/phone-format', phone), ('/etc/workstation/browser-takes-console', take_console)):
        if on:
            write(path, '')
        elif p(path).exists():
            p(path).unlink()
    if phone:
        return
    for u in doc['users']:
        if DRYRUN or not USER_RE.fullmatch(u['name']) or not p(home(u['name'])).exists():
            continue
        for env in session_envs(u['name']):
            number = re.sub(r'\D', '', env.get('DISPLAY', '').split('.')[0])
            if p(f'{home(u["name"])}/.local/share/workstation/phone-format-{number}.json').exists():
                run(['runuser', '-u', u['name'], '--', 'env', *[f'{k}={v}' for k, v in env.items()],
                     f'HOME={home(u["name"])}', 'python3', '-I', f'{LIB}/phone_format.py', 'restore'], check=False)


def setup_desktop_watch(enabled: bool) -> None:
    unit = '/etc/systemd/system/workstation-desktop-watch.service'
    if not enabled:
        run(['systemctl', 'disable', '--now', 'workstation-desktop-watch.service'], check=False)
        if p(unit).exists() and not DRYRUN:
            p(unit).unlink()
        return
    install_lib()
    if write(unit, DESKTOP_WATCH_UNIT):
        run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', 'workstation-desktop-watch.service'])
    run(['systemctl', 'restart', 'workstation-desktop-watch.service'])  # a new program version


def console_holders(users: list[dict], doc: dict) -> list[str]:
    """Who may hold the GPU console: the configured console user first, then console_users."""
    configured = next((u['name'] for u in users if u.get('console')), None)
    return ([configured] if configured else []) + [n for n in doc.get('console_users', []) if n != configured]


def current_console(users: list[dict], doc: dict) -> dict | None:
    """The user who holds the console now: the last one chosen (a switch), else the configured one."""
    holders = console_holders(users, doc)
    if not holders:
        return None
    chosen = p(CONSOLE_STATE).read_text().strip() if p(CONSOLE_STATE).exists() else holders[0]
    chosen = chosen if chosen in holders else holders[0]
    return next(u for u in users if u['name'] == chosen)


def sunshine_conf(name: str, multi: bool, stream: dict, phone: bool = False) -> str:
    text = ('capture = x11\nencoder = software\nchannels = 2\norigin_web_ui_allowed = pc\n'
            f'sw_preset = {stream["encoder_preset"]}\nmin_threads = {stream["encoder_threads"]}\n'
            f'sunshine_name = {socket.gethostname() if not DRYRUN else "workstation"}\n')
    if phone:  # a stream gets the normal desktop: put back what a phone changed before capture starts
        command = f'/usr/bin/python3 -I {LIB}/phone_format.py restore'
        text += f'global_prep_cmd = {json.dumps([{"do": command, "undo": "/usr/bin/true"}])}\n'
    if multi:
        text += (f'file_state = {SUNSHINE_SHARED}/sunshine_state.json\ncert = {SUNSHINE_SHARED}/cacert.pem\n'
                 f'pkey = {SUNSHINE_SHARED}/cakey.pem\n')
    return text


def prepare_shared_sunshine(current: str) -> None:
    """One home for Sunshine's state with several console holders; carries over what the holder already has."""
    shared = p(SUNSHINE_SHARED)
    shared.mkdir(parents=True, exist_ok=True)
    mine = p(f'{home(current)}/.config/sunshine')
    for src, dst in (('sunshine_state.json', 'sunshine_state.json'), ('credentials/cacert.pem', 'cacert.pem'),
                     ('credentials/cakey.pem', 'cakey.pem')):
        if (mine / src).is_file() and not (shared / dst).exists():
            (shared / dst).write_bytes((mine / src).read_bytes())
            os.chmod(shared / dst, 0o600)
    run(['chown', '-R', f'{current}:{current}', SUNSHINE_SHARED])
    os.chmod(shared, 0o700)


def sunshine_credentials(console: dict | None, doc: dict) -> None:
    """Set random admin credentials for Sunshine's local API, once.

    Sunshine takes new credentials only on its command line. This runs before any user
    has a password or a session (first provisioning), so no one but root can see it.
    """
    creds = '/etc/workstation/sunshine-admin'
    if console is None or not doc['stream']['enabled'] or p(creds).exists():
        return
    name = console['name']
    run(['install', '-d', '-m', '0700', f'{home(name)}/.config/sunshine'], user=name)  # as the user: follows nothing as root
    if len(console_holders(doc['users'], doc)) > 1:
        # the credentials go where the shared state is; the file must name it before they are set
        write(f'{home(name)}/.config/sunshine/sunshine.conf', sunshine_conf(name, True, doc['stream'], doc['browser'].get('phone') == 'format'), 0o600, owner=name)
        prepare_shared_sunshine(name)
    password = secrets.token_urlsafe(24)
    run(['sunshine', f'{home(name)}/.config/sunshine/sunshine.conf', '--creds', 'admin', password], user=name)
    write(creds, f'admin\n{password}\n', 0o600)


def setup_tls(doc: dict) -> tuple[str, bool]:
    """Return the certificate path and whether the certificate or key changed."""
    cert, key = f'{TLS_DIR}/cert.pem', f'{TLS_DIR}/key.pem'
    b = doc['browser']
    changed = False
    if b.get('tls_cert') and b.get('tls_key'):
        changed |= write(cert, b['tls_cert'], 0o644)
        changed |= write(key, b['tls_key'], 0o640)
    elif not p(cert).exists():
        p(TLS_DIR).mkdir(parents=True, exist_ok=True)
        run(['openssl', 'req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-days', '3650', '-subj',
             f'/CN=workstation {doc["address"]}', '-addext', f'subjectAltName=IP:{doc["address"]}',
             '-keyout', key, '-out', cert])
        changed = True
    # Behind a sign-in only the gate serves this certificate, and no desktop user may read its key: they
    # are all in ssl-cert. Without a gate the sessions serve it themselves, each as its own person.
    gated = bool(b.get('sign_in'))
    run(['chown', 'root:caddy' if gated else 'root:ssl-cert', key])
    run(['chmod', '0640', key])
    if gated:
        changed |= setup_session_tls()
    return cert, changed


def setup_session_tls() -> bool:
    """A certificate for the sessions behind the gate: they listen inside the guest only and speak plain
    HTTP, but KasmVNC wants a readable certificate in its configuration."""
    cert, key = f'{TLS_DIR}/local.pem', f'{TLS_DIR}/local-key.pem'
    changed = False
    if not p(cert).exists():
        p(TLS_DIR).mkdir(parents=True, exist_ok=True)
        run(['openssl', 'req', '-x509', '-newkey', 'rsa:3072', '-nodes', '-days', '3650', '-subj',
             '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', key, '-out', cert])
        changed = True
    run(['chown', 'root:ssl-cert', key])
    run(['chmod', '0640', key])
    return changed


def fingerprint(cert_path: str) -> str | None:
    target = p(cert_path)
    if not target.exists():
        return None
    try:
        der = ssl.PEM_cert_to_DER_cert(target.read_text())
    except ValueError:
        return None
    digest = hashlib.sha256(der).hexdigest().upper()
    return ':'.join(digest[i:i + 2] for i in range(0, 64, 2))


def setup_console(console: dict | None, doc: dict) -> bool:
    """Configure lightdm (and Sunshine for the console user); bring the console up, restarting it on changes."""
    lightdm = LIGHTDM_CONF
    tv = doc.get('session') == 'tv' and console is not None
    session = TV_SESSION if tv else 'xfce'
    if console is None:
        changed = write(lightdm, '[Seat:*]\nuser-session=xfce\n')
    else:
        changed = write(lightdm, f'[Seat:*]\nuser-session={session}\nautologin-user={console["name"]}\n'
                                 f'autologin-session={session}\nautologin-user-timeout=0\n')
    changed |= write('/etc/X11/default-display-manager', '/usr/sbin/lightdm\n')
    run(['systemctl', 'set-default', 'graphical.target'])
    run(['systemctl', 'enable', 'lightdm.service'])
    stream = doc['stream']['enabled'] and console is not None
    holders = console_holders(doc['users'], doc)
    multi = stream and len(holders) > 1
    for name in (holders if multi else [console['name']] if console is not None else []):
        autostart = f'{home(name)}/.config/autostart/workstation-sunshine.desktop'
        if not stream:
            changed |= remove_owned(autostart, name)
        else:
            changed |= write(f'{home(name)}/.config/sunshine/sunshine.conf', sunshine_conf(name, multi, doc['stream'], doc['browser'].get('phone') == 'format'), 0o600, owner=name)
            # The same user may also have a browser session: only the console (:0) starts Sunshine.
            run_sunshine = console_only(f'systemctl --user reset-failed {SUNSHINE_UNIT}; '  # many switches in a row: start limit
                            f'systemctl --user import-environment DISPLAY XAUTHORITY && systemctl --user restart {SUNSHINE_UNIT}')
            changed |= write(autostart,
                             '[Desktop Entry]\nType=Application\nName=Sunshine (workstation)\n'
                             f'Exec=sh -c "{run_sunshine}"\n'
                             'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n', 0o644, owner=name)
            changed |= write(f'{home(name)}/.config/sunshine/apps.json', console_apps(holders), 0o600, owner=name) \
                if multi and doc['follow_console'] else False
        if tv and name == console['name']:
            changed |= setup_tv_session(name, doc, stream)
        elif multi or (console is not None and name == console['name']):
            changed |= setup_console_session(name, doc.get('console_resolution', '1920x1080'), stream)
    if multi:
        changed |= write(CONSOLE_USERS, ''.join(f'{n}\n' for n in holders))
    if PREVIEW is not None:  # what follows sets up helpers; it never decides whether the console restarts
        if changed:
            run(['systemctl', 'restart', 'lightdm.service'])
        return stream
    if multi:
        prepare_shared_sunshine(console['name'])
        setup_console_switch(holders, doc['follow_console'])
    elif p(CONSOLE_USERS).exists() and not DRYRUN:
        p(CONSOLE_USERS).unlink()
    setup_console_watch(stream)
    take_console = bool(multi and doc['follow_console'] and doc['one_desktop'] and doc['browser']['enabled'])
    phone = doc['browser']['enabled'] and doc['browser'].get('phone') == 'format'
    if phone:
        install_lib()
    setup_phone_format(doc, take_console)
    setup_desktop_watch(take_console or phone)
    # Bring the console up now instead of at the next boot; restart it only when its settings changed.
    run(['systemctl', 'restart' if changed else 'start', 'lightdm.service'])
    return stream


DISPLAYS_XML = '''<?xml version="1.0" encoding="UTF-8"?>

<channel name="displays" version="1.0">
  <property name="Notify" type="int" value="0"/>
  <property name="AutoEnableProfiles" type="bool" value="false"/>
</channel>
'''

POWER_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-power-manager" version="1.0">
  <property name="xfce4-power-manager" type="empty">
    <property name="dpms-enabled" type="bool" value="false"/>
    <property name="blank-on-ac" type="int" value="0"/>
    <property name="lock-screen-suspend-hibernate" type="bool" value="false"/>
  </property>
</channel>
'''


def setup_console_session(name: str, resolution: str, streamed: bool) -> bool:
    """A streamed console must never lock or blank, and it uses the kiosk's resolution.

    A locked console switches lightdm to a greeter on another VT; the session's X server then
    stops drawing and Sunshine streams black. So the lock is given up only while the console
    is streamed; without a stream the files are removed and Xfce locks as usual.
    """
    autostart = f'{home(name)}/.config/autostart'
    # The same user's browser session must keep its size: only the console (:0) is set to the stream's.
    files = {
        f'{autostart}/light-locker.desktop': '[Desktop Entry]\nType=Application\nName=Light Locker\nHidden=true\n',
        f'{autostart}/workstation-console.desktop':
            '[Desktop Entry]\nType=Application\nName=Workstation console\n'
            f'Exec=sh -c "{console_only(f"xset s off -dpms; xrandr -s {resolution}")}"\n'
            'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n',
        f'{home(name)}/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml': POWER_XML,
    }
    changed = False
    for path, content in files.items():
        if streamed:
            changed |= write(path, content, 0o644, owner=name)
        elif path.endswith('workstation-console.desktop'):
            changed |= remove_owned(path, name)  # ours alone; its resolution may differ
        else:
            changed |= remove_owned(path, name, only_if=content)  # keep what the user made their own
    return changed


def install_lib() -> bool:
    """Copy the session programs the guest runs (launcher, mood, ambilight, CEC) to a root-owned place."""
    here = Path(__file__).resolve().parent
    changed = False
    for name, mode in (('provision.py', 0o644), ('bundles.py', 0o644), ('apps.py', 0o644), ('volumes.py', 0o644), ('library.py', 0o644), ('routes.py', 0o755),
                       ('console_watch.py', 0o755), ('desktop_watch.py', 0o755), ('restarts.py', 0o755),
                       ('phone_format.py', 0o755), ('phone_watch.py', 0o644), ('tvhome.py', 0o755), ('mood.py', 0o644), ('moods.json', 0o644), ('ambilight.py', 0o755),
                       ('retro_desktop.py', 0o755), ('dock.py', 0o755), ('phone_home.py', 0o755), ('tvcec.py', 0o755), ('tvhome/index.html', 0o644)):
        changed |= write(f'{LIB}/{name}', (here / name).read_text(), mode)
    for f in sorted((here / 'themes').rglob('*')):   # the theme package (code and manifests)
        if f.is_file() and '__pycache__' not in f.parts:
            changed |= write(f'{LIB}/themes/{f.relative_to(here / "themes")}', f.read_text(), 0o644)
    changed |= write('/usr/local/bin/ws-rice-session', (here / 'ws-rice-session').read_text(), 0o755)
    changed |= write('/usr/local/bin/ws-theme-session', (here / 'ws-theme-session').read_text(), 0o755)
    return changed


def tv_session_script(doc: dict, stream: bool) -> str:
    lines = ['#!/bin/sh', '# The TV session (written by the workstation service).',
             'xset s off -dpms; xset s noblank',
             f'xrandr -s {doc.get("console_resolution", "1920x1080")} 2>/dev/null',
             'openbox --config-file "$HOME/.config/openbox/tv-rc.xml" &',
             'unclutter -idle 2 -root &',
             f'python3 {LIB}/tvhome.py serve &']
    units = ([SUNSHINE_UNIT] if stream else []) + (['workstation-ambilight.service'] if doc.get('ambilight') else [])
    if units:
        lines.append('systemctl --user import-environment DISPLAY XAUTHORITY')
        lines += [f'systemctl --user restart {u}' for u in units]
    if doc.get('ambilight'):
        lines.append(f'python3 {LIB}/ambilight.py configure >"$HOME/.cache/ambilight.log" 2>&1 &')
    if doc.get('cec'):
        lines.append(f'python3 {LIB}/tvcec.py &')
    lines.append(f'exec python3 {LIB}/tvhome.py browser')
    return '\n'.join(lines) + '\n'


OPENBOX_RC = """<?xml version="1.0" encoding="UTF-8"?>
<openbox_config xmlns="http://openbox.org/3.4/rc">
  <focus><focusNew>yes</focusNew><followMouse>no</followMouse></focus>
  <desktops><number>1</number></desktops>
  <keyboard>
    <keybind key="XF86HomePage"><action name="Execute"><command>python3 {lib}/tvhome.py home</command></action></keybind>
    <keybind key="W-Escape"><action name="Execute"><command>python3 {lib}/tvhome.py home</command></action></keybind>
    <keybind key="C-A-h"><action name="Execute"><command>python3 {lib}/tvhome.py home</command></action></keybind>
  </keyboard>
  <applications>
    <application class="*"><decor>no</decor><maximized>yes</maximized><focus>yes</focus></application>
  </applications>
</openbox_config>
"""

AMBILIGHT_UNIT = """[Unit]
Description=HyperHDR screen-edge light (workstation TV)
PartOf=graphical-session.target

[Service]
ExecStart=/usr/bin/hyperhdr
Restart=on-failure
RestartSec=5
"""


def setup_tv_session(name: str, doc: dict, stream: bool) -> bool:
    """The TV: an Openbox session with the tv-home launcher; never locks or blanks."""
    changed = install_lib()
    changed |= write(f'/usr/share/xsessions/{TV_SESSION}.desktop',
                     f'[Desktop Entry]\nName=Workstation TV\nExec=/usr/local/bin/{TV_SESSION}-session\nType=Application\n')
    changed |= write(f'/usr/local/bin/{TV_SESSION}-session', tv_session_script(doc, stream), 0o755)
    tv = doc.get('tv') or {}
    changed |= write('/etc/workstation/tv.json', json.dumps({'apps': tv.get('apps', list(TV_APPS)),
                                                             'jellyfin_url': tv.get('jellyfin_url')}) + '\n')
    changed |= write(f'{home(name)}/.config/openbox/tv-rc.xml', OPENBOX_RC.format(lib=LIB), 0o644, owner=name)
    if doc.get('ambilight'):
        a = doc['ambilight']
        changed |= write('/etc/workstation/ambilight.json', json.dumps(
            {'wled': a['wled'], 'port': a['port'], 'edges': a['edges'], 'bottom_gap': a['bottom_gap']}) + '\n')
        changed |= write(f'{home(name)}/.config/systemd/user/workstation-ambilight.service', AMBILIGHT_UNIT, 0o644, owner=name)
        run(['systemctl', 'disable', '--now', 'hyperhdr@.service'], check=False)  # the package's system unit is not used
    return changed


def mood_users(users: list[dict], doc: dict) -> list[str]:
    """Users whose desktop carries the mood: every user of a desktop workstation."""
    if doc.get('session') == 'tv':
        return []
    themed = set(theme_users(doc))
    return [u['name'] for u in users if u['name'] not in themed and (u.get('console') or (u.get('browser') and doc['browser']['enabled']))]


def theme_users(doc: dict) -> dict[str, dict]:
    """Users with a desktop theme (they keep it instead of the mood) -> their resolved desktop block."""
    if doc.get('session') == 'tv':
        return {}
    return {u['name']: u['desktop'] for u in doc['users']
            if u.get('desktop') and (u.get('console') or (u.get('browser') and doc['browser']['enabled']))}


THEME_STATE = '.local/share/workstation/theme-owned.json'


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _app_docks(doc: dict, name: str) -> list[str]:
    return [s['dock'] for s in doc.get('apps') or [] if s['dock'] and name in s['users']]


def _set_block(path: str, name: str, body: str | None) -> bool:
    """Put (or with None remove) the managed block of the theme into a file of the user."""
    old = read_owned(path, name)
    text = old or ''
    begin, end = themelib.BLOCK_BEGIN, themelib.BLOCK_END
    if begin in text and end in text:
        head, rest = text.split(begin, 1)
        text = head + rest.split(end, 1)[1].lstrip('\n')
    if body is not None:
        text = text.rstrip('\n') + ('\n\n' if text.strip() else '') + f'{begin}\n{body}{end}\n'
    if text == (old or '') or (old is None and body is None):
        return False
    return write(path, text, 0o644, owner=name)


def _remove_theme(name: str, keep: set[str]) -> bool:
    """Remove what the theme wrote for this user (only files that still read as written) except the paths in keep."""
    state_path = f'{home(name)}/{THEME_STATE}'
    raw = read_owned(state_path, name)
    if raw is None:
        return False
    try:
        state = json.loads(raw)
    except ValueError:
        state = {}
    changed = False
    for path, sha in state.get('files', {}).items():
        if path not in keep and path.startswith(home(name) + '/'):
            changed |= remove_owned(path, name, only_sha256=sha)
    for path in state.get('blocks', []):
        if path not in keep and path.startswith(home(name) + '/'):
            changed |= _set_block(path, name, None)
    return changed


def _seeds(name: str, desktop: dict) -> dict[str, str]:
    """Settings files of the user that the theme only creates: not when the user has changed or made their own."""
    raw = read_owned(f'{home(name)}/{THEME_STATE}', name)
    try:
        ours = json.loads(raw)['files'] if raw else {}
    except (ValueError, KeyError):
        ours = {}
    out = {}
    for path, content in themelib.user_seeds(name, desktop).items():
        current = read_owned(path, name)
        if current is None or _sha(current) in (_sha(content), ours.get(path)):
            out[path] = content
    return out


def setup_theme(doc: dict) -> list[str]:
    """Write the theme of every themed user and take it away from users who no longer have one.

    The files written are listed (with hashes) in the user's profile; switching the theme off or to
    another one removes exactly those that were not changed by hand. Returns the users to refresh live.
    """
    wanted = theme_users(doc)
    marker = '/etc/workstation/theme-users'
    before = p(marker).read_text().split() if p(marker).exists() else []
    changed = []
    if wanted:
        install_lib()
        for path, content in themelib.system_files(list(wanted.values()), sorted({i for s in doc.get('apps') or [] for i in s.get('icons', [])})).items():
            write(path, content)
    setup_greeter(doc, wanted)
    for name, desktop in wanted.items():
        files = themelib.user_files(name, desktop, _app_docks(doc, name))
        files.update(_seeds(name, desktop))
        blocks = themelib.user_blocks(name, desktop)
        keep = set(files) | set(blocks)
        did = _remove_theme(name, keep)   # parts that were switched off since the last apply
        did |= any([write(path, content, 0o644, owner=name) for path, content in files.items()])
        did |= any([_set_block(path, name, body) for path, body in blocks.items()])
        state = {'files': {path: _sha(content) for path, content in files.items()}, 'blocks': sorted(blocks)}
        write(f'{home(name)}/{THEME_STATE}', json.dumps(state, sort_keys=True) + '\n', 0o644, owner=name)
        if did:
            changed.append(name)
        # the mood's own files would fight the theme (its autostart reads rice.json)
        for stale in (f'{home(name)}/.config/autostart/workstation-rice.desktop', f'{home(name)}/.local/share/workstation/rice.json'):
            remove_owned(stale, name)
    for name in before:
        if name not in wanted and USER_RE.fullmatch(name) and (DRYRUN or p(home(name)).exists()):
            if _remove_theme(name, set()):
                changed.append(name)
            remove_owned(f'{home(name)}/{THEME_STATE}', name)
    write(marker, ''.join(n + '\n' for n in wanted))
    return changed


GREETER_CONF = '/etc/lightdm/lightdm-gtk-greeter.conf.d/50-workstation-theme.conf'
GREETER_BG = '/usr/share/backgrounds/workstation-greeter.png'


def setup_greeter(doc: dict, wanted: dict[str, dict]) -> None:
    """The login screen (and the lock screen, which is the same greeter) follows the theme of the console user."""
    console = next((u['name'] for u in doc['users'] if u.get('console')), None)
    desktop = wanted.get(console) if console else None
    if desktop is None or not desktop['system_theme']:
        for path in (GREETER_CONF, GREETER_BG):
            if p(path).exists():
                p(path).unlink()
        return
    m = themelib.load(desktop['theme'])
    themelib.art.use(m)
    wall = desktop['wallpaper']
    if wall:
        cols, rows = 480, 270
        rgb, _ = themelib.art.render_scene(wall['scene'], cols, rows)
        target = p(GREETER_BG)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(themelib.art.png(cols, rows, rgb, 4))
    write(GREETER_CONF, themelib.style.greeter_conf(m, GREETER_BG if wall else ''))


def apply_theme_live(names: list[str], active: list[str]) -> int:
    """Run the theme in every running session of these users (active ones apply it, the others switch it off)."""
    count = 0
    for name in names:
        for env in session_envs(name):
            arg = [] if name in active else ['--off']
            run(['runuser', '-u', name, '--', 'env', *[f'{k}={v}' for k, v in env.items()], f'HOME={home(name)}',
                 '/usr/local/bin/ws-theme-session', *arg], check=False)
            count += 1
    return count


def setup_mood(mood: dict, names: list[str]) -> list[str]:
    """Write the mood and the files that carry it; return the users whose files changed."""
    install_lib()
    write(moodlib.MOOD_FILE, json.dumps(mood, sort_keys=True) + '\n')
    write('/etc/workstation/mood-users', ''.join(n + '\n' for n in names))
    changed = []
    for name in names:
        files = moodlib.user_files(mood, name)
        if any([write(path, content, 0o644, owner=name) for path, content in files.items()]):
            changed.append(name)
        for old in p(f'{home(name)}/.local/share/workstation').glob('wallpaper*.svg'):
            if str(old) not in {str(p(f)) for f in files}:
                old.unlink()
    return changed


def session_envs(name: str) -> list[dict]:
    """Environment of each running Xfce session of a user (lightdm console or KasmVNC)."""
    if DRYRUN:
        return []
    out = []
    uid = pwd.getpwnam(name).pw_uid
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != uid or (proc / 'comm').read_text().strip() != 'xfce4-session':
                continue
            env = dict(item.split('=', 1) for item in (proc / 'environ').read_bytes().decode(errors='replace').split('\0')
                       if '=' in item)
        except OSError:
            continue
        out.append({k: env[k] for k in ('DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'XAUTHORITY') if k in env})
    return out


def apply_mood_live(names: list[str]) -> int:
    """Re-apply the mood in every running session of these users; return how many sessions."""
    count = 0
    for name in names:
        for env in session_envs(name):
            run(['runuser', '-u', name, '--', 'env', *[f'{k}={v}' for k, v in env.items()], f'HOME={home(name)}',
                 '/usr/local/bin/ws-rice-session'], check=False)
            count += 1
    return count


def current_mood(configured: dict) -> dict:
    """The configured mood, unless it is unchanged since the last apply and was changed live since then."""
    mark = '/etc/workstation/mood-from-config'
    if p(mark).exists() and p(mark).read_text().strip() == configured['id'] and p(moodlib.MOOD_FILE).exists():
        try:
            return moodlib.validate(json.loads(p(moodlib.MOOD_FILE).read_text()))
        except (ValueError, moodlib.Invalid):
            pass
    write(mark, configured['id'] + '\n')
    return configured


def mood_command(mood: dict) -> dict:
    mood = moodlib.validate(mood)
    names = [n for n in (p('/etc/workstation/mood-users').read_text().split() if p('/etc/workstation/mood-users').exists() else [])
             if USER_RE.fullmatch(n)]
    setup_mood(mood, names)
    return {'mood': mood['id'], 'revision': mood['revision'], 'sessions': apply_mood_live(names)}


SUDOERS_USB = """# written by the workstation service: USB/IP from the caller's own SSH tunnel only
ALL ALL=(root) NOPASSWD: /usr/local/sbin/ws-usb-root
"""


SSHD_USB = '/etc/ssh/sshd_config.d/50-workstation-usb.conf'


def usb_port(name: str, index: int) -> int:
    """The tunnel port of a user, as ws-usb computes it (32000 + uid % 1000)."""
    uid = 1000 + index if DRYRUN else pwd.getpwnam(name).pw_uid
    return 32000 + uid % 1000


def sshd_usb(users: list[dict]) -> str:
    out = ['# written by the workstation service: each user may log in with their password and open',
           '# only their own USB/IP tunnel port (ws-usb); nothing else is forwarded']
    for i, u in enumerate(users):
        port = usb_port(u['name'], i)
        out += [f'Match User {u["name"]}', '    PasswordAuthentication yes', '    AllowTcpForwarding remote',
                f'    PermitListen localhost:{port} 127.0.0.1:{port}', '    X11Forwarding no', '    AllowAgentForwarding no']
    return '\n'.join(out) + '\nMatch all\n'


def setup_usbip(doc: dict) -> None:
    here = Path(__file__).resolve().parent
    if doc.get('usb_remote') != 'usbip':
        removed = False
        for path in ('/etc/sudoers.d/workstation-usb', '/usr/local/sbin/ws-usb-root', '/usr/local/bin/ws-usb', SSHD_USB):
            if p(path).exists():
                p(path).unlink()
                removed |= path == SSHD_USB
        if removed:
            run(['systemctl', 'reload', 'ssh'], check=False)
        return
    if write(SSHD_USB, sshd_usb(doc['users']), 0o644):
        try:
            run(['sshd', '-t'])
        except Exception:
            p(SSHD_USB).unlink()
            raise
        run(['systemctl', 'reload', 'ssh'], check=False)
    write('/usr/local/bin/ws-usb', (here / 'ws-usb').read_text(), 0o755)
    write('/usr/local/sbin/ws-usb-root', (here / 'ws-usb-root').read_text(), 0o755)
    write('/etc/modules-load.d/workstation-usbip.conf', 'vhci-hcd\n')
    write('/etc/sudoers.d/workstation-usb.new', SUDOERS_USB, 0o440)
    run(['visudo', '-cf', '/etc/sudoers.d/workstation-usb.new'])
    os.replace(p('/etc/sudoers.d/workstation-usb.new'), p('/etc/sudoers.d/workstation-usb'))
    run(['modprobe', 'vhci-hcd'], check=False)


def client_settings(quality: str) -> dict[str, str]:
    fps, crf = STREAM_PROFILES[quality]
    settings = {'video_quality': '10', 'video_stream_quality': str(crf), 'framerate': str(fps),
                'framerate_image_mode': str(fps), 'framerate_streaming_mode': str(fps), 'gop': str(fps)}
    if quality != 'mobile':
        settings.update(max_video_resolution_x='1920', max_video_resolution_y='1080')
    return settings


def phone_manifest(assets: Path) -> str:
    """"Add to home screen" then opens the desktop full screen; the icon is KasmVNC's own."""
    icons = [{'src': f'./assets/{f.name}', 'sizes': '192x192', 'type': 'image/png'}
             for f in sorted(assets.glob('*_192x192-*.png'))[:1]]
    return json.dumps({'name': 'Workstation', 'short_name': 'Desktop', 'start_url': './', 'scope': './',
                       'display': 'standalone', 'background_color': '#141418', 'theme_color': '#141418',
                       'icons': icons}) + '\n'


def setup_client_defaults(quality: str, phone: str = 'controls') -> bool:
    """Serve KasmVNC's page with the profile's defaults for the client's settings (once per profile
    in a browser, so what a person changes there stays). Returns True when a file changed."""
    source, copy = p(KASM_WWW), p(KASM_WWW_COPY)
    if quality == 'off' or not source.is_dir():
        return False
    marker = f'{quality}-1'
    settings = client_settings(quality)
    body = ','.join(f"{k}:'{v}'" for k, v in settings.items())
    script = (f"<script>(function(){{try{{var m='{marker}';if(localStorage.getItem('ws_stream_profile')===m)return;"
              f"var d={{{body}}};for(var k in d)localStorage.setItem(k,d[k]);localStorage.setItem('ws_stream_profile',m)}}"
              f"catch(e){{}}}})();</script>")
    # phones only (the script itself decides): finger controls, and the mobile profile to start with
    if phone != 'off':
        script += (f'<script>window.wsPhoneProfile={json.dumps(client_settings("mobile"))};'
                   f'window.wsPhoneMode={json.dumps(phone)}</script>'
                   '<script src="./ws-phone.js"></script><link rel="stylesheet" href="./ws-phone.css">')
    copy.mkdir(parents=True, exist_ok=True)
    changed = False
    own = {} if phone == 'off' else {'ws-manifest.webmanifest': phone_manifest(source / 'assets')}
    for name in () if phone == 'off' else ('ws-phone.js', 'ws-phone.css'):
        own[name] = (Path(__file__).resolve().parent / 'phone' / name).read_text()
    for name, content in own.items():
        changed |= write(f'{KASM_WWW_COPY}/{name}', content)
    for entry in sorted(source.iterdir()):
        target = copy / entry.name
        if entry.name in ('index.html', 'vnc.html'):
            page = entry.read_text()
            changed |= write(f'{KASM_WWW_COPY}/{entry.name}', page.replace('<head>', '<head>' + script, 1))
        elif not target.is_symlink() or os.readlink(target) != f'{KASM_WWW}/{entry.name}':
            if target.is_symlink() or target.exists():
                target.unlink()
            target.symlink_to(f'{KASM_WWW}/{entry.name}')
            changed = True
    for stale in copy.iterdir():
        if not (source / stale.name).exists() and stale.name not in own:
            stale.unlink()
            changed = True
    return changed


def _read_owned(path: str, owner: str) -> str:
    """A file in a user's home, read as root without following anything the user may have linked."""
    fd, name = _open_parent(path, owner, create=PREVIEW is None)
    if fd is None:
        return ''
    try:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)) as f:
            return f.read(1 << 16)
    except OSError:
        return ''  # not there; a link is refused by the write that follows
    finally:
        os.close(fd)


def _without_pem(yaml: str) -> str:
    return ''.join(line for line in yaml.splitlines(True) if not line.lstrip().startswith(('pem_certificate:', 'pem_key:')))


def free_ports(names: list[str], gated: bool) -> None:
    """Before any session starts: end what still holds a port that another will take. These are the desktops of
    people who left, the desktops that move to another port, and a gate that is no longer wanted."""
    for env in sorted(p('/etc/workstation/kasm').glob('*.env')) if p('/etc/workstation/kasm').exists() else []:
        if env.stem not in names:
            run(['systemctl', 'disable', '--now', f'workstation-kasm@{env.stem}.service'], check=False)
            if not DRYRUN and PREVIEW is None:
                env.unlink()
    running = kasm_sessions()
    for i, name in enumerate(names):
        old = running.get(name)
        if old and old.get('local_port', old['port']) != KASM_BASE_PORT + i + (1 if gated else 0):
            run(['systemctl', 'stop', f'workstation-kasm@{name}.service'], check=False)
    if not gated and p('/etc/systemd/system/workstation-gate.service').exists():
        run(['systemctl', 'stop', 'workstation-gate.service'], check=False)


def setup_browser(users: list[dict], doc: dict, cert: str, tls_changed: bool = False) -> list[dict]:
    """Set up a KasmVNC session per browser user; restart a session only when something it uses changed."""
    unit = KASM_UNIT
    if 'library' in (doc.get('volumes') or []):
        unit = unit.replace('EnvironmentFile=/etc/workstation/kasm/%i.env\n',
                            'EnvironmentFile=/etc/workstation/kasm/%i.env\nEnvironmentFile=-/etc/workstation/library/%i.env\n')
    # Behind a gate a session speaks plain HTTP: no certificate concerns it, so none restarts it.
    gated = bool(doc['browser'].get('sign_in'))
    shared = write('/etc/systemd/system/workstation-kasm@.service', unit) | (tls_changed and not gated)
    # KasmVNC adds a screen for each extra browser window. Left alone, Xfce's display daemon
    # asks about each one and may save a profile that later switches the first screen off.
    shared |= write('/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/displays.xml', DISPLAYS_XML)
    quality = doc['browser']['quality']
    if PREVIEW is None:
        setup_client_defaults(quality, doc['browser'].get('phone', 'controls'))  # read per request: no restart needed
    httpd = f'server:\n  http:\n    httpd_directory: {KASM_WWW_COPY}\n' if quality != 'off' and p(KASM_WWW).is_dir() else ''
    run(['systemctl', 'daemon-reload'])
    write('/usr/local/bin/ws-keys', (Path(__file__).resolve().parent / 'ws-keys').read_text(), 0o755)
    write('/etc/workstation/keys', doc['browser'].get('mirror_keys', '') + '\n')
    sessions = []
    browser_users = [u for u in users if u['browser']] if doc['browser']['enabled'] else []
    console = next((u for u in users if u.get('console')), None)
    mirror = doc['browser']['enabled'] and doc['browser'].get('mirror_console') and console is not None
    if doc['browser']['enabled'] and doc.get('one_desktop'):
        # one desktop per holder: their browser shows the console, a second desktop would be a second instance
        held = set(console_holders(users, doc))
        browser_users = [dict(u, mirror=True) if u['name'] in held else u for u in browser_users]
        browser_users += [dict(u, mirror=True) for u in users if u['name'] in held and u not in browser_users
                          and not any(b['name'] == u['name'] for b in browser_users)]
    elif mirror and console not in browser_users:
        browser_users.append(dict(console, mirror=True))
    # Behind a sign-in, the gate takes the browser port and checks the person; each session then
    # listens inside the guest only and asks for no password of its own.
    free_ports([u['name'] for u in browser_users], gated)
    for i, u in enumerate(browser_users):
        name, display = u['name'], KASM_BASE_DISPLAY + i
        port = KASM_BASE_PORT + i + (1 if gated else 0)
        vnc = f'{home(name)}/.vnc'
        extra = 'WS_KASM_ARGS=-DisableBasicAuth\n' if gated else ''
        run(['loginctl', 'enable-linger', name])
        changed = write(f'/etc/workstation/kasm/{name}.env', f'WS_DISPLAY={display}\n{extra}')
        w, h = doc.get('console_resolution', '1920x1080').split('x')
        desktop = KASM_MIRROR_DESKTOP.format(w=w, h=h) if u.get('mirror') else KASM_DESKTOP
        yaml = KASM_YAML.format(
            port=port, cert=f'{TLS_DIR}/local.pem' if gated else cert,
            key=f'{TLS_DIR}/local-key.pem' if gated else f'{TLS_DIR}/key.pem', desktop=desktop,
            interface='  interface: 127.0.0.1\n' if gated else '', ssl='false' if gated else 'true',
            httpd=httpd)
        relevant = _without_pem if gated else str  # behind the gate the certificate lines do not matter
        before = relevant(_read_owned(f'{vnc}/kasmvnc.yaml', name))
        write(f'{vnc}/kasmvnc.yaml', yaml, 0o644, owner=name)
        changed |= before != relevant(yaml)
        changed |= write(f'{vnc}/xstartup', MIRROR_XSTARTUP if u.get('mirror') else XSTARTUP, 0o755, owner=name)
        changed |= write(f'{vnc}/.de-was-selected', '', 0o644, owner=name)
        run(['kasmvncpasswd', '-u', name, '-w', f'{home(name)}/.kasmpasswd'], stdin=f'{u["password"]}\n{u["password"]}\n',
            user=name)
        run(['systemctl', 'enable', f'workstation-kasm@{name}.service'])
        # KasmVNC rereads its password file, so a new password needs no restart.
        run(['systemctl', 'restart' if shared or changed else 'start', f'workstation-kasm@{name}.service'])
        sessions.append({'user': name, 'port': KASM_BASE_PORT if gated else port, 'local_port': port, 'display': display,
                         **({'mirror': True} if u.get('mirror') else {})})
    return sessions


def setup_gate(doc: dict, sessions: list[dict], cert: str, tls_changed: bool = False) -> None:
    """Behind a sign-in: Caddy on the browser port asks the sign-in about every request (with the
    request's cookies) and opens the session of the guest user the answer names; else no gate."""
    sign_in = doc['browser'].get('sign_in')
    unit = '/etc/systemd/system/workstation-gate.service'
    if not sign_in or not sessions:
        if p(unit).exists():
            run(['systemctl', 'disable', '--now', 'workstation-gate.service'], check=False)
            if PREVIEW is not None:
                return
            p(unit).unlink()
            p(GATE_CONF).unlink(missing_ok=True)
        return
    url = urllib.parse.urlsplit(sign_in['check'])
    header = sign_in['user_header']
    users = '\n'.join(f'\t\t\t{s["user"]} {s["local_port"]}' for s in sessions)
    conf = (GATE_CADDYFILE.replace('@PORT@', str(KASM_BASE_PORT)).replace('@CERT@', cert)
            .replace('@KEY@', f'{TLS_DIR}/key.pem').replace('@HEADER@', header)
            .replace('@ORIGIN@', f'https://{url.netloc}').replace('@HOST@', url.hostname or '')
            .replace('@PATH@', url.path).replace('@USERS@', users))
    changed = write(GATE_CONF, conf) | write(unit, GATE_UNIT) | tls_changed
    run(['systemctl', 'disable', '--now', 'caddy.service'], check=False)  # the package's own site on :80
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', 'workstation-gate.service'])
    run(['systemctl', 'restart' if changed else 'start', 'workstation-gate.service'])


def rule(nets: list[str], proto: str, ports: str) -> list[str]:
    out = []
    for net in nets:
        family = 'ip6' if ipaddress.ip_network(net).version == 6 else 'ip'
        out.append(f'        {family} saddr {net} {proto} dport {ports} accept')
    return out


EGRESS_KEPT = '/etc/workstation/egress.json'  # the output chain as it was loaded and whom it limits
ADMIN_GROUPS = ('sudo', 'admin', 'wheel', 'docker', 'lxd', 'incus-admin', 'libvirt', 'disk')
NAMED_RE = re.compile(r'[0-9]+(-[0-9]+)?')


def _lines(path: str) -> list[list[str]]:
    f = p(path)
    return [x.split(':') for x in f.read_text().splitlines()] if f.exists() else []


def egress_who(names: list[str]) -> list[str]:
    """The user ids these people's programs run under: their own, and those of the accounts their containers use
    (a container on the host's network connects under one of these)."""
    uids = [x[2] for x in _lines('/etc/passwd') if x[0] in names]
    ranges = [f'{x[1]}-{int(x[1]) + int(x[2]) - 1}' for x in _lines('/etc/subuid') if x[0] in names and int(x[2]) > 0]
    return [x for x in [*uids, *ranges] if NAMED_RE.fullmatch(x)]


def egress_chain(egress: dict) -> str:
    """Closes the listed targets to what these people start. Answers to connections that came in stay."""
    who = egress_who(egress.get('users') or [])
    if not egress.get('blocked') or not who:
        return ''
    lines = ['    chain output {', '        type filter hook output priority 0; policy accept;',
             '        ct state established,related accept', '        oif lo accept']
    for entry in egress['blocked']:
        net = ipaddress.ip_network(entry['to'])
        ports = ', '.join(str(int(x)) for x in entry.get('ports') or [])
        lines.append(f'        meta skuid {{ {", ".join(who)} }} {"ip6" if net.version == 6 else "ip"} daddr {net} '
                     + (f'meta l4proto {{ tcp, udp }} th dport {{ {ports} }} ' if ports else '') + 'reject')
    return '\n'.join([*lines, '    }']) + '\n'


def egress_health() -> dict | None:
    """Whether the block is still as apply loaded it, and who of the limited people could lift it."""
    kept = p(EGRESS_KEPT)
    if not kept.exists():
        return None
    now = run(['nft', 'list', 'chain', 'inet', 'workstation', 'output'], check=False)
    was = json.loads(kept.read_text())
    admins = {m for x in _lines('/etc/group') if x[0] in ADMIN_GROUPS and len(x) == 4 for m in x[3].split(',')}
    return {'ok': now.strip() == was['chain'].strip(), 'can_lift': sorted(set(was['users']) & admins)}


def setup_firewall(doc: dict, sessions: list[dict], sunshine: bool) -> None:
    ssh = [doc['source_network']]
    if doc.get('usb_remote') == 'usbip':  # users open their USB/IP tunnel from where they work
        nets = doc['browser']['allowed_networks'] + (doc['stream']['allowed_networks'] if sunshine else [])
        ssh += [n for n in dict.fromkeys(nets) if n not in ssh]
    lines = rule(ssh, 'tcp', '22')
    if sessions:
        ports = '{ ' + ', '.join(str(n) for n in sorted({s['port'] for s in sessions})) + ' }'
        lines += rule(doc['browser']['allowed_networks'], 'tcp', ports)
    if sunshine:
        lines += rule(doc['stream']['allowed_networks'], 'tcp', '{ ' + ', '.join(map(str, SUNSHINE_TCP)) + ' }')
        lines += rule(doc['stream']['allowed_networks'], 'udp', '{ ' + ', '.join(SUNSHINE_UDP) + ' }')
    prerouting = PREROUTING if doc.get('reverse_path_filter') else ''
    output = egress_chain(doc.get('egress') or {})
    write('/etc/nftables.conf', NFT.format(rules='\n'.join(lines), prerouting=prerouting, output=output), 0o755)
    run(['systemctl', 'enable', 'nftables.service'])
    run(['nft', '-f', '/etc/nftables.conf'])
    if output:  # nft writes it back in its own words
        listed = run(['nft', 'list', 'chain', 'inet', 'workstation', 'output'])
        write(EGRESS_KEPT, json.dumps({'chain': listed, 'users': doc['egress']['users']}), 0o600)
    else:
        p(EGRESS_KEPT).unlink(missing_ok=True)


ROUTES_HOOKS = [f'/etc/networkd-dispatcher/{state}.d/50-workstation-routes'
                for state in ('routable', 'degraded', 'configured')]
# networkd would otherwise drop the rules below as not its own whenever it is restarted
NETWORKD_KEEP = '/etc/systemd/networkd.conf.d/50-workstation.conf'


ROUTES_KEPT = '/etc/workstation-routes.json'  # the networks of each card, read by routes.py


NETWORKD_CONF = ('# Written by the workstation service (routes.py).\n[Network]\n'
                 'ManageForeignRoutes=no\nManageForeignRoutingPolicyRules=no\n')


def network_restarts(doc: dict) -> bool:
    """Whether setup_routes restarts the guest's network service."""
    kept = p(NETWORKD_KEEP)
    if doc.get('reverse_path_filter'):
        return not kept.exists() or kept.read_text() != NETWORKD_CONF
    return kept.exists()


def setup_routes(doc: dict) -> None:
    """Several network cards: each answers for itself (routes.py), again whenever a card gets its address."""
    command = ['python3', '-B', f'{LIB}/routes.py']
    if doc.get('reverse_path_filter'):
        install_lib()
        if write(NETWORKD_KEEP, NETWORKD_CONF):
            run(['systemctl', 'restart', 'systemd-networkd.service'])
        for hook in ROUTES_HOOKS:
            write(hook, f'#!/bin/sh\n# Written by the workstation service.\nexec python3 -B {LIB}/routes.py\n', 0o755)
        if doc.get('routes'):
            write(ROUTES_KEPT, json.dumps(doc['routes']) + '\n')
        else:
            p(ROUTES_KEPT).unlink(missing_ok=True)
        run(command)
    elif p(NETWORKD_KEEP).exists():
        run([*command, 'clear'])
        for path in (*ROUTES_HOOKS, NETWORKD_KEEP, ROUTES_KEPT):
            p(path).unlink(missing_ok=True)
        run(['systemctl', 'restart', 'systemd-networkd.service'])


def keep_host_keys() -> None:
    """A changed network makes cloud-init take the VM for new: it must not renew the SSH host keys then."""
    write('/etc/cloud/cloud.cfg.d/99-workstation.cfg',
          '# Written by the workstation service: the service knows this guest by these keys.\nssh_deletekeys: false\n')


NO_DUMPS = '/etc/sysctl.d/60-workstation-no-dumps.conf'


def setup_crash_dumps(on: bool) -> None:
    """Off by default: collecting a dump of a process with the GPU memory window mapped ran a guest out of memory."""
    if not on:
        run(['systemctl', 'mask', '--now', 'apport.service'], check=False)
        write(NO_DUMPS, '# Written by the workstation service (crash_dumps is off).\nkernel.core_pattern=|/bin/false\n')
        run(['sysctl', '-q', '-p', NO_DUMPS])
    elif p(NO_DUMPS).exists():
        p(NO_DUMPS).unlink()
        run(['systemctl', 'unmask', 'apport.service'])
        run(['systemctl', 'enable', '--now', 'apport.service'], check=False)


def gpu_report() -> dict:
    if DRYRUN:
        return {'renderer': None, 'vulkan': None}
    egl = run(['eglinfo', '-B', '-p', 'surfaceless'], check=False)
    m = re.search(r'OpenGL core profile renderer: (.+)', egl)
    vk = run(['vulkaninfo', '--summary'], check=False)
    names = re.findall(r'deviceName\s*=\s*(.+)', vk)
    return {'renderer': m.group(1).strip() if m else None,
            'vulkan': next((n.strip() for n in names if 'llvmpipe' not in n or 'Venus' in n), names[0].strip() if names else None)}


def keep_library(doc: dict) -> bool:
    """A library volume set up earlier and still attached stays in use when it is taken out of the configuration
    (a plan never detaches a disk): otherwise programs would look elsewhere and its data would seem gone."""
    if 'library' in (doc.get('volumes') or []) or not p('/etc/workstation/volumes/library').exists():
        return False
    try:
        find_disk(vollib.VOLUMES['library'][0])
    except RuntimeError:
        return False
    doc['volumes'] = [*(doc.get('volumes') or []), 'library']
    return True


def apply(doc: dict) -> dict:
    users = doc['users']
    console = current_console(users, doc)
    leave_desktops_to_the_timer()
    install_packages(doc)
    set_timezone(doc.get('timezone'))
    kept = keep_library(doc)
    volumes = setup_volumes(doc)
    create_users(users, console_holders(users, doc))
    workspace = setup_workspace(doc)
    setup_library(doc)
    library = point_at_library(doc)
    sunshine_credentials(console, doc)
    set_passwords(users)
    cert, tls_changed = setup_tls(doc)
    sunshine = setup_console(console, doc)
    if doc.get('mood') is not None:
        setup_mood(current_mood(doc['mood']), mood_users(users, doc))
    themed_changed = setup_theme(doc)
    setup_apps(doc)
    sessions = setup_browser(users, doc, cert, tls_changed)
    setup_gate(doc, sessions, cert, tls_changed)
    setup_usbip(doc)
    keep_host_keys()
    setup_crash_dumps(doc['crash_dumps'])
    setup_routes(doc)
    setup_firewall(doc, sessions, sunshine)
    setup_restarts(doc)
    if doc.get('mood') is not None:
        apply_mood_live(mood_users(users, doc))
    apply_theme_live(themed_changed, list(theme_users(doc)))
    fp = fingerprint(cert)
    return {'kasm': [{'user': s['user'], 'port': s['port'], 'fingerprint': fp, **({'mirror': True} if s.get('mirror') else {})}
                     for s in sessions],
            'sunshine': sunshine, **({'volumes': volumes} if volumes else {}),
            **({'library': library} if library else {}),
            **({'library_note': 'the library volume is no longer configured but its disk is still attached: it stays '
                                'in use as before (docs/volumes.md)'} if kept else {}),
            **({'workspace': workspace} if doc.get('workspace') else {}), **gpu_report()}


def preview(doc: dict) -> dict:
    """What `apply` with this document would end: the console's session, browser desktops, the gate. Runs the
    same setup code and writes nothing; whatever it cannot tell is said instead of guessed."""
    global PREVIEW
    PREVIEW = []
    try:
        for name in doc.get('volumes') or []:
            mount = vollib.VOLUMES[name][2]
            if not p(f'/etc/workstation/volumes/{name}').exists() or not (DRYRUN or run(['findmnt', '-n', '--task', '1', '-M', mount], check=False).strip()):
                raise Unpredictable(f'the {name} volume is not set up yet')
        users = doc['users']
        cert, tls_changed = setup_tls(doc)
        setup_console(current_console(users, doc), doc)
        setup_gate(doc, setup_browser(users, doc, cert, tls_changed), cert, tls_changed)
        if network_restarts(doc):
            run(['systemctl', 'restart', 'systemd-networkd.service'])
        ends = [u for u in dict.fromkeys(PREVIEW)
                if u in ('lightdm.service', 'workstation-gate.service', 'systemd-networkd.service')
                or u.startswith('workstation-kasm@')]
        return {'ends': ends}
    except Exception as exc:  # noqa: BLE001 - whatever stops it, the answer is "cannot tell"
        return {'unpredictable': str(exc)[:200]}
    finally:
        PREVIEW = None


def tcp_answers(port: int) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=5):
            return True
    except OSError:
        return False


def tls_answers(port: int) -> bool:
    ctx = ssl.create_default_context(cafile=str(p(f'{TLS_DIR}/cert.pem')))
    ctx.check_hostname = False
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
            with ctx.wrap_socket(sock):
                return True
    except (OSError, ssl.SSLError):
        return False


def addresses(ip_json: str) -> dict:
    """Global addresses per interface from `ip -j addr`."""
    try:
        links = json.loads(ip_json)
    except ValueError:
        return {}
    out = {}
    for link in links if isinstance(links, list) else []:
        found = [f'{a["local"]}/{a["prefixlen"]}' for a in link.get('addr_info', []) if a.get('scope') == 'global']
        if found:
            out[link.get('ifname', '?')] = found
    return out


def kept_copies() -> list[dict]:
    """What restores left beside and is still there, with the size they measured (guest/restore.py writes it).
    Read here: the installed copies of this program come without the restore program."""
    try:
        found = json.loads(p('/var/lib/workstation/restore/kept.json').read_text())['kept']
    except (OSError, ValueError, KeyError):
        return []
    return [e for e in found if os.path.lexists(e['path'])]


def kasm_sessions() -> dict[str, dict]:
    """Each person's browser session: its port, and behind the sign-in gate the port of the session itself."""
    kasm_dir = p('/etc/workstation/kasm')
    found = []
    for env in kasm_dir.glob('*.env') if kasm_dir.exists() else []:
        text = env.read_text()
        m = re.search(r'WS_DISPLAY=([0-9]+)', text)
        if m:
            found.append((int(m.group(1)), env.stem, '-DisableBasicAuth' in text))
    out = {}
    for display, name, gated in sorted(found):
        port = KASM_BASE_PORT + display - KASM_BASE_DISPLAY
        out[name] = {'port': KASM_BASE_PORT, 'local_port': port + 1} if gated else {'port': port}
    return out


def busy(strict: bool = False) -> dict:
    """Who is being served a picture right now: a Moonlight stream, or an open browser desktop (a scheduled
    backup waits for both). A tab that stays open counts as well. strict: what cannot be told is an error."""
    open_in = [name for name, s in kasm_sessions().items()
               if run(['ss', '-Htn', 'state', 'established', f'( sport = :{s.get("local_port", s["port"])} )'],
                      check=strict).strip()]
    return {'moonlight': sunshine_busy(strict), 'browser': open_in}


def health() -> dict:
    out = {**gpu_report(), 'kasm': {}, 'sunshine': None, 'console': None, 'fingerprint': fingerprint(f'{TLS_DIR}/cert.pem'),
           'addresses': addresses(run(['ip', '-j', 'addr', 'show'], check=False))}
    for name, session in kasm_sessions().items():
        active = run(['systemctl', 'is-active', f'workstation-kasm@{name}.service'], check=False).strip() == 'active'
        xstartup = p(f'{home(name)}/.vnc/xstartup')
        mirror = xstartup.exists() and 'kasmxproxy' in xstartup.read_text()
        if 'local_port' in session:  # behind the sign-in gate: the gate's port outside, the session inside
            ok = active and tcp_answers(session['local_port']) and tls_answers(KASM_BASE_PORT)
        else:
            ok = active and tls_answers(session['port'])
        out['kasm'][name] = {'ok': ok, **session, **({'mirror': True} if mirror else {})}
    out['volumes'] = {n: bool(run(['findmnt', '-n', '-M', vollib.VOLUMES[n][2]], check=False).strip())
                      for n in vollib.VOLUMES if p(f'/etc/workstation/volumes/{n}').exists()}
    out['console'] = run(['systemctl', 'is-active', 'lightdm.service'], check=False).strip() == 'active'
    try:
        out['mood'] = json.loads(p(moodlib.MOOD_FILE).read_text()).get('id')
    except (OSError, ValueError):
        out['mood'] = None
    if egress := egress_health():
        out['egress'] = egress
    import restarts
    if waiting := restarts.report(p('/var/lib/workstation/restarts.json'), p('/run/reboot-required')):
        out['restarts'] = waiting
    if copies := kept_copies():
        out['old_copies'] = copies  # what restores left beside; they use room until a person deletes them
    conf_text = p('/etc/lightdm/lightdm.conf.d/50-workstation.conf').read_text() if p('/etc/lightdm/lightdm.conf.d/50-workstation.conf').exists() else ''
    if f'autologin-session={TV_SESSION}' in conf_text:
        try:
            with urllib.request.urlopen('http://127.0.0.1:8765/state.json', timeout=5) as resp:  # noqa: S310 (local launcher)
                out['tv_home'] = bool(json.loads(resp.read()).get('apps') is not None)
        except (OSError, ValueError):
            out['tv_home'] = False
    holder, session, sunshine = console_state()
    out['console_user'], out['console_session'] = holder, session
    if holder and p(f'{home(holder)}/.config/autostart/workstation-sunshine.desktop').exists():
        out['sunshine'] = sunshine
    return out


def console_holder() -> str | None:
    conf = p(LIGHTDM_CONF)
    m = re.search(r'^autologin-user=(\S+)$', conf.read_text(), re.M) if conf.exists() else None
    return m.group(1) if m else None


def session_state(sid: str) -> str:
    return run(['loginctl', 'show-session', sid, '-p', 'State', '--value'], check=False).strip()


def console_session(sessions: str, user: str | None, state_of=lambda sid: 'active') -> bool:
    """loginctl list-sessions output: does USER have a session on the seat (the GPU console)? A browser
    session has no seat, and a logged-out one that is "closing" does not count."""
    for line in sessions.splitlines():
        cols = line.split()
        if len(cols) >= 4 and cols[2] == user and cols[3] == 'seat0' and state_of(cols[0]) != 'closing':
            return True
    return False


def console_state() -> tuple[str | None, bool, bool]:
    """(holder, the holder has a console session, Sunshine runs for the holder)."""
    holder = console_holder()
    if holder is None:
        return None, False, False
    session = console_session(run(['loginctl', 'list-sessions', '--no-legend'], check=False), holder, session_state)
    sunshine = run(['systemctl', f'--machine={holder}@', '--user', 'is-active', SUNSHINE_UNIT], check=False).strip() == 'active'
    return holder, session, sunshine


def require_sunshine() -> None:
    if DRYRUN:
        return
    _, session, sunshine = console_state()
    if not sunshine:
        raise RuntimeError('Sunshine is not running: ' + ('console has no session' if not session else
                           'the console has a session, but Sunshine did not start (see the guest journal)'))


def moonlight_list() -> dict:
    """Who is paired, who holds the console, and whether Sunshine runs; answers while Sunshine is down."""
    holder, session, sunshine = console_state()
    clients = None
    if sunshine:
        call, _ = sunshine_api()
        clients = [c.get('name') for c in call('GET', '/api/clients/list').get('named_certs', [])]
    return {'console_user': holder, 'console_session': session, 'sunshine': sunshine, 'clients': clients,
            'addresses': addresses(run(['ip', '-j', 'addr', 'show'], check=False))}


def sunshine_api():
    """Return call(method, path, body) for Sunshine's local API, once Sunshine has its certificate."""
    user, password = p('/etc/workstation/sunshine-admin').read_text().splitlines()[:2]
    conf = p('/etc/lightdm/lightdm.conf.d/50-workstation.conf').read_text()
    console = re.search(r'autologin-user=(\S+)', conf).group(1)
    shared = p(f'{SUNSHINE_SHARED}/cacert.pem')
    cacert = shared if shared.exists() or p(CONSOLE_USERS).exists() else p(f'{home(console)}/.config/sunshine/credentials/cacert.pem')
    # Sunshine starts with the console session and creates its certificate on first start.
    deadline = time.monotonic() + SUNSHINE_WAIT
    while True:
        try:
            ctx = ssl.create_default_context(cafile=str(cacert))
            break
        except (FileNotFoundError, ssl.SSLError):
            if time.monotonic() > deadline:
                raise RuntimeError(f'Sunshine did not answer within {SUNSHINE_WAIT:g} s: no certificate in '
                                   f'{home(console)}/.config/sunshine/credentials (is the console session up?)') from None
            time.sleep(2)
    ctx.check_hostname = False
    import base64
    auth = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()

    def call(method: str, path: str, body: dict | None = None) -> dict:
        while True:
            req = urllib.request.Request(f'https://127.0.0.1:47990{path}', method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={'Authorization': auth, 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:  # noqa: S310 (local API)
                    return json.loads(resp.read() or b'{}')
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ConnectionError) as exc:
                if time.monotonic() > deadline:
                    raise RuntimeError(f'Sunshine did not answer within {SUNSHINE_WAIT:g} s: {exc}') from None
                time.sleep(2)
    return call, deadline


def check_client_name(name: str) -> None:
    if not re.fullmatch(r'[A-Za-z0-9 ._-]{1,40}', name):
        raise Invalid('bad client name')


def sunshine_forget(name: str) -> dict:
    """Unpair every client called NAME: Sunshine refuses a client certificate it holds twice."""
    check_client_name(name)
    require_sunshine()
    call, _ = sunshine_api()
    gone = 0
    for client in call('GET', '/api/clients/list').get('named_certs', []):
        if client.get('name') == name and client.get('uuid'):
            call('POST', '/api/clients/unpair', {'uuid': client['uuid']})
            gone += 1
    return {'forgotten': gone}


def sunshine_accept(pin: str, name: str) -> dict:
    if not re.fullmatch(r'[0-9]{4}', pin):
        raise Invalid('bad PIN')
    check_client_name(name)
    require_sunshine()
    call, deadline = sunshine_api()
    while True:
        pending = call('GET', '/api/pin').get('pairings', [])
        if pending:
            break
        if time.monotonic() > deadline:
            raise RuntimeError(f'no pending pairing: start pairing in Moonlight first (add the host there; it shows a PIN) - waited {SUNSHINE_WAIT:g} s')
        time.sleep(2)
    if len(pending) > 1:
        # Another pairing (e.g. a guest user's own client) is waiting too; never guess which is the kiosk.
        raise RuntimeError(f'more than one Moonlight pairing is waiting ({len(pending)}); none was accepted')
    result = call('POST', '/api/pin', {'pairing_id': pending[0]['id'], 'pin': pin, 'name': name})
    if result.get('status') is not True:
        raise RuntimeError(f'Sunshine refused the PIN: {result}')
    return {'paired': name}


KASM_UNIT = """[Unit]
Description=KasmVNC browser session of %i (workstation)
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/home

[Service]
Type=forking
User=%i
EnvironmentFile=/etc/workstation/kasm/%i.env
ExecStartPre=-/usr/bin/vncserver -kill :${WS_DISPLAY}
ExecStart=/usr/bin/vncserver :${WS_DISPLAY} -hw3d -drinode /dev/dri/renderD128 $WS_KASM_ARGS
ExecStop=/usr/bin/vncserver -kill :${WS_DISPLAY}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""

KASM_YAML = """network:
  protocol: http
{interface}  websocket_port: {port}
  ssl:
    pem_certificate: {cert}
    pem_key: {key}
    require_ssl: {ssl}
desktop:
{desktop}
{httpd}"""
# The header naming the person is removed first, so only the sign-in's answer can set it; a person
# the sign-in lets in who has no session here gets 403.
GATE_CADDYFILE = """{
\tadmin off
\tauto_https off
}

:@PORT@ {
\ttls @CERT@ @KEY@
\troute {
\t\trequest_header -@HEADER@
\t\tforward_auth @ORIGIN@ {
\t\t\turi @PATH@
\t\t\theader_up Host @HOST@
\t\t\tcopy_headers @HEADER@
\t\t}
\t\tmap {http.request.header.@HEADER@} {ws_port} {
@USERS@
\t\t\tdefault 0
\t\t}
\t\t@nobody expression `{ws_port} == "0"`
\t\trespond @nobody "No desktop for this account on this workstation." 403
\t\treverse_proxy 127.0.0.1:{ws_port}
\t}
}
"""
GATE_UNIT = """[Unit]
Description=Sign-in gate in front of the browser sessions (workstation)
After=network-online.target
Wants=network-online.target

[Service]
User=caddy
Group=caddy
ExecStart=/usr/bin/caddy run --config /etc/workstation/gate/Caddyfile --adapter caddyfile
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/caddy

[Install]
WantedBy=multi-user.target
"""

KASM_DESKTOP = '  allow_resize: true'
# The mirror has the console's size; the browser scales it (open it with ?resize=scale).
KASM_MIRROR_DESKTOP = '  resolution:\n    width: {w}\n    height: {h}\n  allow_resize: false'

MIRROR_XSTARTUP = """#!/bin/sh
# Browser view of the GPU console (KasmVNC): kasmxproxy copies display :0 into this one.
# The console restarts (login, provisioning); the copy follows it.
export XAUTHORITY="$HOME/.Xauthority"
# Key codes are passed on, so both need the same key for each character (checked again: a session
# that starts later, or a changed layout, drops them).
while :; do ws-keys "$DISPLAY" :0; sleep 20; done &
while :; do
    kasmxproxy -a :0 -v "$DISPLAY" -f 30
    sleep 2
done
"""

XSTARTUP = """#!/bin/sh
# Browser session (KasmVNC). Vulkan programs render on the GPU; the finished frame is
# copied, because KasmVNC's X server cannot take GPU buffers directly.
export MESA_VK_WSI_DEBUG=sw
# Flatpak apps (VS Code, Discord, Prism) need the user's runtime directory; lingering creates it.
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
unset SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS
# Logging out ends this session only. The browser's X server stays, so a new session follows; the phone's
# start page belongs to the ended one and goes with it.
while :; do
    dbus-launch --exit-with-session startxfce4
    pkill -u "$(id -u)" -f "phone_home\\.py $DISPLAY( |$)"
    sleep 2
done
"""

# With several interfaces: drop a packet whose source is not routed back through the interface
# it came in on, so no network can borrow the source address of another (the rules below match
# source networks on every interface). DHCP replies, router advertisements and duplicate address
# detection come before an address or route exists.
PREROUTING = """    chain prerouting {
        type filter hook prerouting priority -150; policy accept;
        iif lo accept
        udp sport 67 udp dport 68 accept
        icmpv6 type { nd-router-advert, nd-neighbor-solicit } accept
        fib saddr . iif oif missing drop
    }
"""

NFT = """#!/usr/sbin/nft -f
# Written by the workstation service; changes are overwritten.
table inet workstation
delete table inet workstation
table inet workstation {{
{prerouting}    chain input {{
        type filter hook input priority 0; policy drop;
        ct state established,related accept
        ct state invalid drop
        iif lo accept
        meta l4proto {{ icmp, ipv6-icmp }} accept
        udp sport 67 udp dport 68 accept
        udp sport 547 udp dport 546 accept
{rules}
    }}
    chain forward {{
        type filter hook forward priority 0; policy drop;
    }}
{output}}}
"""


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else 'apply'
    try:
        if cmd == 'apply':
            doc = validate(json.loads(sys.stdin.read()))
            result = apply(doc)
        elif cmd == 'health':
            result = health()
        elif cmd == 'busy' and len(argv) == 2:
            result = busy()
        elif cmd == 'preview':
            result = preview(validate(json.loads(sys.stdin.read())))
        elif cmd == 'keep-host-keys':
            keep_host_keys()
            result = {}
        elif cmd == 'restart-pending':
            install_lib()
            result = json.loads(run(['python3', '-B', f'{LIB}/restarts.py', 'now']) or '{}')
        elif cmd == 'mood':
            result = mood_command(json.loads(sys.stdin.read()))
        elif cmd == 'console' and 3 <= len(argv) <= 5:
            flags = set(argv[3:])
            if not flags <= {'--launch', '--force'} or len(flags) != len(argv[3:]):
                raise Invalid('usage: provision.py console USER [--launch] [--force]')
            result, code = switch_console(argv[2], launch='--launch' in flags, force='--force' in flags)
            print(json.dumps(result))
            return code
        elif cmd == 'console-finish' and (len(argv) == 3 or (len(argv) == 4 and argv[3] == '--force')):
            if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,30}', argv[2]) or argv[2] not in (
                    p(CONSOLE_USERS).read_text().split() if p(CONSOLE_USERS).exists() else []):
                raise Invalid('bad user name')
            result = finish_switch(argv[2], force=len(argv) == 4)
        elif cmd == 'dynamic' and len(argv) == 3:
            result = refresh_dynamic(argv[2], json.loads(sys.stdin.read()))
        elif cmd == 'moonlight-list' and len(argv) == 2:
            result = moonlight_list()
        elif cmd == 'sunshine-accept' and len(argv) == 3:
            result = sunshine_accept(sys.stdin.readline().strip(), argv[2])  # PIN on stdin: not visible in ps
        elif cmd == 'sunshine-forget' and len(argv) == 3:
            result = sunshine_forget(argv[2])
        else:
            raise Invalid('usage: provision.py apply|mood|console USER|moonlight-list|health|busy|dynamic NAME (list on stdin)|sunshine-accept NAME (PIN on stdin)|sunshine-forget NAME')
    except (Invalid, KeyError, ValueError, TypeError) as exc:
        print(json.dumps({'error': f'invalid input: {exc}'}))
        return 2
    except (RuntimeError, OSError) as exc:
        print(json.dumps({'error': str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

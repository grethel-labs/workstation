#!/usr/bin/env python3
"""Set up a workstation guest (Ubuntu 26.04). Run as root; reads one JSON document on stdin.

    provision.py apply                 set up users, GPU console, browser sessions, Sunshine, firewall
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
import urllib.request
from pathlib import Path

ROOT = os.environ.get('WS_GUEST_ROOT', '')
DRYRUN = os.environ.get('WS_GUEST_DRYRUN') == '1'
CMDLOG = os.environ.get('WS_GUEST_CMDLOG')
SUNSHINE_WAIT = 120.0  # seconds for Sunshine to start and for Moonlight to ask for pairing
SUNSHINE_UNIT = 'app-dev.lizardbyte.app.Sunshine.service'  # the package's user unit; 'sunshine.service' is only an alias once enabled

PACKAGES = ('xfce4', 'xfce4-terminal', 'xfce4-goodies', 'dbus-x11', 'lightdm', 'lightdm-gtk-greeter', 'xserver-xorg-core',
            'xserver-xorg-input-libinput', 'mesa-utils', 'mesa-utils-bin', 'vulkan-tools', 'mesa-vulkan-drivers',
            'pipewire', 'pipewire-pulse', 'wireplumber', 'nftables', 'qemu-guest-agent', 'openssl', 'curl',
            'ca-certificates', 'ssl-cert')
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
SUNSHINE_TCP = (47984, 47989, 48010)
SUNSHINE_UDP = ('47998-48000', '48002', '48010')
TLS_DIR = '/etc/workstation/tls'
GROUPS = 'render,video,input,ssl-cert'


class Invalid(ValueError):
    pass


def p(path: str) -> Path:
    return Path(ROOT + path)


def run(argv: list[str], stdin: str | None = None, check: bool = True, user: str | None = None) -> str:
    if user is not None:
        argv = ['runuser', '-u', user, '--'] + argv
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
    target.parent.mkdir(parents=True, exist_ok=True)
    changed = not target.exists() or target.read_text() != content
    if changed:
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
    fd, name = _open_parent(path, owner, create=True)
    try:
        try:
            old = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(old) as f:
                changed = f.read() != content
        except FileNotFoundError:
            changed = True
        except OSError as exc:
            raise RuntimeError(f'refusing to write {path}: it is a symbolic link or unreadable') from exc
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


def remove_owned(path: str, owner: str, only_if: str | None = None) -> bool:
    """Remove a file this service wrote in a user's home (only when it still reads only_if, if given)."""
    fd, name = _open_parent(path, owner, create=False)
    if fd is None:
        return False
    try:
        if only_if is not None:
            try:
                ofd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return False
            except OSError:
                return False  # a link or unreadable: not ours, leave it
            with os.fdopen(ofd) as f:
                if f.read() != only_if:
                    return False
        try:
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
    ipaddress.ip_address(doc['address'])
    for part in ('browser', 'stream'):
        for net in doc[part].get('allowed_networks', []):
            ipaddress.ip_network(net, strict=True)
    ipaddress.ip_network(doc['source_network'], strict=True)
    if not re.fullmatch(r'[0-9]{3,4}x[0-9]{3,4}', str(doc.get('console_resolution', '1920x1080'))):
        raise Invalid('bad console resolution')
    screens = int(doc.get('screens', 1))
    if not 1 <= screens <= 4:
        raise Invalid('screens out of range')
    return doc


# --- steps ----------------------------------------------------------------------------

def install_packages() -> None:
    run(['apt-get', 'update', '-q'])
    run(['apt-get', 'install', '-y', '-q', *PACKAGES])
    cache = '/var/cache/workstation'
    p(cache).mkdir(parents=True, exist_ok=True)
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


def create_users(users: list[dict]) -> None:
    for u in users:
        if user_exists(u['name']):
            run(['usermod', '-aG', GROUPS, u['name']])
        else:
            run(['useradd', '--create-home', '--shell', '/bin/bash', '--groups', GROUPS, u['name']])


def set_passwords(users: list[dict]) -> None:
    run(['chpasswd'], stdin=''.join(f'{u["name"]}:{u["password"]}\n' for u in users))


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
    run(['chown', 'root:ssl-cert', key])
    run(['chmod', '0640', key])
    return cert, changed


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
    lightdm = '/etc/lightdm/lightdm.conf.d/50-workstation.conf'
    if console is None:
        changed = write(lightdm, '[Seat:*]\nuser-session=xfce\n')
    else:
        changed = write(lightdm, f'[Seat:*]\nuser-session=xfce\nautologin-user={console["name"]}\n'
                                 'autologin-session=xfce\nautologin-user-timeout=0\n')
    changed |= write('/etc/X11/default-display-manager', '/usr/sbin/lightdm\n')
    run(['systemctl', 'set-default', 'graphical.target'])
    run(['systemctl', 'enable', 'lightdm.service'])
    stream = doc['stream']['enabled'] and console is not None
    if console is not None:
        name = console['name']
        autostart = f'{home(name)}/.config/autostart/workstation-sunshine.desktop'
        if not stream:
            changed |= remove_owned(autostart, name)
        else:
            changed |= write(f'{home(name)}/.config/sunshine/sunshine.conf',
                             'capture = x11\nencoder = software\nchannels = 2\norigin_web_ui_allowed = pc\n'
                             f'sunshine_name = {socket.gethostname() if not DRYRUN else "workstation"}\n',
                             0o600, owner=name)
            changed |= write(autostart,
                             '[Desktop Entry]\nType=Application\nName=Sunshine (workstation)\n'
                             'Exec=sh -c "systemctl --user import-environment DISPLAY XAUTHORITY && '
                             f'systemctl --user restart {SUNSHINE_UNIT}"\n'
                             'X-GNOME-Autostart-enabled=true\nNoDisplay=true\n', 0o644, owner=name)
    if console is not None:
        changed |= setup_console_session(console['name'], doc.get('console_resolution', '1920x1080'), stream)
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
    files = {
        f'{autostart}/light-locker.desktop': '[Desktop Entry]\nType=Application\nName=Light Locker\nHidden=true\n',
        f'{autostart}/workstation-console.desktop':
            '[Desktop Entry]\nType=Application\nName=Workstation console\n'
            f'Exec=sh -c "xset s off -dpms; xrandr -s {resolution}"\n'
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


def setup_browser(users: list[dict], doc: dict, cert: str, tls_changed: bool = False) -> list[dict]:
    """Set up a KasmVNC session per browser user; restart a session only when something it uses changed."""
    shared = write('/etc/systemd/system/workstation-kasm@.service', KASM_UNIT) | tls_changed
    # KasmVNC adds a screen for each extra browser window. Left alone, Xfce's display daemon
    # asks about each one and may save a profile that later switches the first screen off.
    shared |= write('/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/displays.xml', DISPLAYS_XML)
    run(['systemctl', 'daemon-reload'])
    sessions = []
    browser_users = [u for u in users if u['browser']] if doc['browser']['enabled'] else []
    for i, u in enumerate(browser_users):
        name, display, port = u['name'], KASM_BASE_DISPLAY + i, KASM_BASE_PORT + i
        vnc = f'{home(name)}/.vnc'
        changed = write(f'/etc/workstation/kasm/{name}.env', f'WS_DISPLAY={display}\n')
        changed |= write(f'{vnc}/kasmvnc.yaml', KASM_YAML.format(port=port, cert=cert, key=f'{TLS_DIR}/key.pem'),
                         0o644, owner=name)
        changed |= write(f'{vnc}/xstartup', XSTARTUP, 0o755, owner=name)
        changed |= write(f'{vnc}/.de-was-selected', '', 0o644, owner=name)
        run(['kasmvncpasswd', '-u', name, '-w', f'{home(name)}/.kasmpasswd'], stdin=f'{u["password"]}\n{u["password"]}\n',
            user=name)
        run(['systemctl', 'enable', f'workstation-kasm@{name}.service'])
        # KasmVNC rereads its password file, so a new password needs no restart.
        run(['systemctl', 'restart' if shared or changed else 'start', f'workstation-kasm@{name}.service'])
        sessions.append({'user': name, 'port': port, 'display': display})
    keep = {u['name'] for u in browser_users}
    for env in sorted(p('/etc/workstation/kasm').glob('*.env')) if p('/etc/workstation/kasm').exists() else []:
        if env.stem not in keep:
            run(['systemctl', 'disable', '--now', f'workstation-kasm@{env.stem}.service'], check=False)
            if not DRYRUN:
                env.unlink()
    return sessions


def rule(nets: list[str], proto: str, ports: str) -> list[str]:
    out = []
    for net in nets:
        family = 'ip6' if ipaddress.ip_network(net).version == 6 else 'ip'
        out.append(f'        {family} saddr {net} {proto} dport {ports} accept')
    return out


def setup_firewall(doc: dict, sessions: list[dict], sunshine: bool) -> None:
    lines = rule([doc['source_network']], 'tcp', '22')
    if sessions:
        ports = '{ ' + ', '.join(str(s['port']) for s in sessions) + ' }'
        lines += rule(doc['browser']['allowed_networks'], 'tcp', ports)
    if sunshine:
        lines += rule(doc['stream']['allowed_networks'], 'tcp', '{ ' + ', '.join(map(str, SUNSHINE_TCP)) + ' }')
        lines += rule(doc['stream']['allowed_networks'], 'udp', '{ ' + ', '.join(SUNSHINE_UDP) + ' }')
    write('/etc/nftables.conf', NFT.format(rules='\n'.join(lines)), 0o755)
    run(['systemctl', 'enable', 'nftables.service'])
    run(['nft', '-f', '/etc/nftables.conf'])


def gpu_report() -> dict:
    if DRYRUN:
        return {'renderer': None, 'vulkan': None}
    egl = run(['eglinfo', '-B', '-p', 'surfaceless'], check=False)
    m = re.search(r'OpenGL core profile renderer: (.+)', egl)
    vk = run(['vulkaninfo', '--summary'], check=False)
    names = re.findall(r'deviceName\s*=\s*(.+)', vk)
    return {'renderer': m.group(1).strip() if m else None,
            'vulkan': next((n.strip() for n in names if 'llvmpipe' not in n or 'Venus' in n), names[0].strip() if names else None)}


def apply(doc: dict) -> dict:
    users = doc['users']
    console = next((u for u in users if u.get('console')), None)
    install_packages()
    create_users(users)
    sunshine_credentials(console, doc)
    set_passwords(users)
    cert, tls_changed = setup_tls(doc)
    sunshine = setup_console(console, doc)
    sessions = setup_browser(users, doc, cert, tls_changed)
    setup_firewall(doc, sessions, sunshine)
    fp = fingerprint(cert)
    return {'kasm': [{'user': s['user'], 'port': s['port'], 'fingerprint': fp} for s in sessions],
            'sunshine': sunshine, **gpu_report()}


def tls_answers(port: int) -> bool:
    ctx = ssl.create_default_context(cafile=str(p(f'{TLS_DIR}/cert.pem')))
    ctx.check_hostname = False
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
            with ctx.wrap_socket(sock):
                return True
    except (OSError, ssl.SSLError):
        return False


def health() -> dict:
    out = {**gpu_report(), 'kasm': {}, 'sunshine': None, 'console': None, 'fingerprint': fingerprint(f'{TLS_DIR}/cert.pem')}
    kasm_dir = p('/etc/workstation/kasm')
    sessions = []
    for env in kasm_dir.glob('*.env') if kasm_dir.exists() else []:
        m = re.search(r'WS_DISPLAY=([0-9]+)', env.read_text())
        if m:
            sessions.append((int(m.group(1)), env.stem))
    for display, name in sorted(sessions):
        port = KASM_BASE_PORT + display - KASM_BASE_DISPLAY
        active = run(['systemctl', 'is-active', f'workstation-kasm@{name}.service'], check=False).strip() == 'active'
        out['kasm'][name] = {'ok': active and tls_answers(port), 'port': port}
    out['console'] = run(['systemctl', 'is-active', 'lightdm.service'], check=False).strip() == 'active'
    conf = p('/etc/lightdm/lightdm.conf.d/50-workstation.conf')
    m = re.search(r'autologin-user=(\S+)', conf.read_text()) if conf.exists() else None
    if m and p(f'{home(m.group(1))}/.config/autostart/workstation-sunshine.desktop').exists():
        state = run(['systemctl', f'--machine={m.group(1)}@', '--user', 'is-active', SUNSHINE_UNIT], check=False)
        out['sunshine'] = state.strip() == 'active'
    return out


def sunshine_api():
    """Return call(method, path, body) for Sunshine's local API, once Sunshine has its certificate."""
    user, password = p('/etc/workstation/sunshine-admin').read_text().splitlines()[:2]
    conf = p('/etc/lightdm/lightdm.conf.d/50-workstation.conf').read_text()
    console = re.search(r'autologin-user=(\S+)', conf).group(1)
    cacert = p(f'{home(console)}/.config/sunshine/credentials/cacert.pem')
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
    call, deadline = sunshine_api()
    while True:
        pending = call('GET', '/api/pin').get('pairings', [])
        if pending:
            break
        if time.monotonic() > deadline:
            raise RuntimeError(f'no pending Moonlight pairing within {SUNSHINE_WAIT:g} s')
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

[Service]
Type=forking
User=%i
EnvironmentFile=/etc/workstation/kasm/%i.env
ExecStartPre=-/usr/bin/vncserver -kill :${WS_DISPLAY}
ExecStart=/usr/bin/vncserver :${WS_DISPLAY} -hw3d -drinode /dev/dri/renderD128
ExecStop=/usr/bin/vncserver -kill :${WS_DISPLAY}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""

KASM_YAML = """network:
  protocol: http
  websocket_port: {port}
  ssl:
    pem_certificate: {cert}
    pem_key: {key}
    require_ssl: true
desktop:
  allow_resize: true
"""

XSTARTUP = """#!/bin/sh
# Browser session (KasmVNC). Vulkan programs render on the GPU; the finished frame is
# copied, because KasmVNC's X server cannot take GPU buffers directly.
export MESA_VK_WSI_DEBUG=sw
unset SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS
exec dbus-launch --exit-with-session startxfce4
"""

NFT = """#!/usr/sbin/nft -f
# Written by the workstation service; changes are overwritten.
table inet workstation
delete table inet workstation
table inet workstation {{
    chain input {{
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
}}
"""


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else 'apply'
    try:
        if cmd == 'apply':
            doc = validate(json.loads(sys.stdin.read()))
            result = apply(doc)
        elif cmd == 'health':
            result = health()
        elif cmd == 'sunshine-accept' and len(argv) == 3:
            result = sunshine_accept(sys.stdin.readline().strip(), argv[2])  # PIN on stdin: not visible in ps
        elif cmd == 'sunshine-forget' and len(argv) == 3:
            result = sunshine_forget(argv[2])
        else:
            raise Invalid('usage: provision.py apply|health|sunshine-accept NAME (PIN on stdin)|sunshine-forget NAME')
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

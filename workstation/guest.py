"""Provision and check a workstation guest over SSH as wsadmin."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .config import Provisioning, SecretRef, Workstation, palette, mirror_keys
from .ssh import RemoteError, SshRunner

GUEST_DIR = Path(__file__).resolve().parents[1] / 'guest'
REMOTE_DIR = '/var/lib/workstation'


def mood_document(mood_id: str, revision: int = 1) -> dict:
    entry = palette()['moods'][mood_id]  # KeyError for an unknown mood
    return {'version': 1, 'id': mood_id, 'labels': entry['labels'], 'colors': dict(entry['colors']),
            'motion': dict(entry['motion']), 'revision': revision}


def _resolved(value):
    """The apps with every secret reference read now (keys of the AI gateway); only for the document sent to the guest."""
    if isinstance(value, SecretRef):
        return value.resolve()
    if isinstance(value, dict):
        return {k: _resolved(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolved(v) for v in value]
    return value


def guest_document(ws: Workstation, prov: Provisioning, console_resolution: str = '1920x1080',
                   timezone: str | None = None) -> dict:
    """The JSON document provision.py reads on stdin; resolves the secrets."""
    a = ws.ambilight
    return {
        'address': ws.address,
        'users': [{'name': u.name, 'password': u.password.resolve(), 'console': u.console, 'browser': u.browser,
                   'desktop': u.desktop, 'vault_unlock': u.vault_unlock}
                  for u in ws.users],
        'screens': ws.screens,
        'restart_force_days': ws.restart_force_days,
        'crash_dumps': ws.crash_dumps,
        'egress': {'blocked': ws.egress_blocked, 'users': [u.name for u in ws.users if not u.full_egress]}
                  if ws.egress_blocked else {},
        'browser': {'enabled': ws.browser.enabled, 'allowed_networks': ws.browser.allowed_networks,
                    'tls_cert': ws.browser.tls_cert.resolve() if ws.browser.tls_cert else None,
                    'tls_key': ws.browser.tls_key.resolve() if ws.browser.tls_key else None,
                    'mirror_console': ws.browser.mirror_console,
                    'mirror_keys': mirror_keys(ws.browser.extra_characters),
                    'quality': ws.browser.quality, 'phone': ws.browser.phone,
                    'sign_in': ({'check': ws.browser.sign_in.check, 'user_header': ws.browser.sign_in.user_header}
                                if ws.browser.sign_in else None)},
        'session': ws.session,
        'bundles': ws.bundles,
        'apps': _resolved(ws.apps),
        'mood': mood_document(ws.mood) if ws.mood else None,
        'usb_remote': ws.usb.remote,
        'tv': {'apps': ws.tv.apps, 'jellyfin_url': ws.tv.jellyfin_url} if ws.tv else None,
        'ambilight': {'wled': a.wled, 'port': a.port, 'edges': a.edges, 'bottom_gap': a.bottom_gap} if a else None,
        'cec': ws.cec,
        'console_users': ws.console_users,
        'follow_console': ws.follow_console,
        'one_desktop': ws.one_desktop,
        'stream': {'enabled': ws.stream.enabled, 'allowed_networks': ws.stream.allowed_networks,
                   'encoder_preset': ws.stream.encoder_preset, 'encoder_threads': ws.stream.encoder_threads},
        'source_network': prov.source_network,
        'reverse_path_filter': len(ws.interfaces) > 1,
        'routes': {f'eth{n}': i.routes for n, i in enumerate(ws.interfaces) if i.routes},  # cloud-init's names
        'console_resolution': console_resolution,
        'timezone': timezone,
        'volumes': sorted(ws.volumes),
        'workspace': ({'group': ws.workspace.group, 'projects': [{'url': x.url, 'path': x.path} for x in ws.workspace.projects]}
                      if ws.workspace else None),
    }


def stocktake_request(ws: Workstation) -> dict:
    """What the stock-take needs to know from the configuration; no secrets."""
    mods = []
    for app in ws.apps:
        for instance in (app.get('options') or {}).get('instances', []) if app.get('id') == 'minecraft' else []:
            for item in [*instance.get('mods', []), *instance.get('shaderpacks', [])]:
                if item.get('url'):
                    mods.append({'filename': item.get('filename') or item['url'].rsplit('/', 1)[-1],
                                 'sha256': item['sha256'], 'url': item['url']})
    return {'exclude': ws.backup_exclude, 'always': ws.backup_always, 'mods': mods}


def _json(out: str) -> dict:
    lines = out.strip().splitlines()
    try:
        return json.loads(lines[-1]) if lines else {}
    except ValueError:
        raise RemoteError(f'guest answer is not JSON: {out[-200:]}') from None


READ_ONLY = ['systemd-run', '--wait', '--pipe', '--quiet', '--collect',
             '-p', 'ProtectSystem=strict', '-p', 'ProtectHome=read-only']


class Guest:
    def __init__(self, runner: SshRunner) -> None:
        self.runner = runner

    def wait_ready(self, timeout: float = 900) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.runner.run(['cloud-init', 'status', '--wait'], timeout=max(30.0, deadline - time.monotonic()))
                return
            except RemoteError as exc:
                if exc.returncode == 2:
                    return  # finished with recoverable errors only, e.g. deprecated keys in Proxmox's user data
                if 'Host key verification failed' in str(exc):
                    if 'SSH host key' in str(exc):
                        raise  # waiting does not change the key; the sentence already says what to do
                    raise RemoteError(f'{exc}: the guest presents another SSH host key than the trusted one') from None
                if time.monotonic() > deadline:
                    raise RemoteError(f'guest not ready within {int(timeout)} s: {exc}') from None
                time.sleep(10)

    def forget_host_key(self) -> None:
        self.runner.forget_host_key()

    def _upload(self) -> None:
        self.runner.run(['sudo', 'install', '-d', '-o', 'wsadmin', '-m', '0755', REMOTE_DIR])
        # sudo: an older guest may hold bytecode that root wrote (before -B below).
        self.runner.run(['sudo', 'rm', '-rf', f'{REMOTE_DIR}/guest'])
        self.runner.copy(GUEST_DIR, f'{REMOTE_DIR}/guest')

    def quiesce(self, action: str) -> None:
        """Before ('prepare') and after ('restore') a snapshot: see guest/quiesce.py."""
        if action == 'prepare':
            self._upload()
        self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/quiesce.py', action], timeout=600)

    def provision(self, ws: Workstation, prov: Provisioning, console_resolution: str = '1920x1080',
                  timezone: str | None = None) -> dict:
        self._upload()
        doc = json.dumps(guest_document(ws, prov, console_resolution, timezone))
        try:
            out = self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/provision.py', 'apply'], stdin=doc, timeout=3600)
        except RemoteError as exc:
            try:
                detail = _json(exc.stdout).get('error')
            except RemoteError:
                detail = None
            raise RemoteError(f'{ws.name}: provisioning failed: {detail or exc}') from None
        return _json(out)

    def preview(self, ws: Workstation, prov: Provisioning, console_resolution: str = '1920x1080',
                timezone: str | None = None) -> dict:
        """What a setup would end in the running guest; only this program is copied there. It runs with the
        system read-only, so whatever it would write fails instead and the answer is "cannot tell"."""
        doc = json.dumps(guest_document(ws, prov, console_resolution, timezone))
        return self._plain(['preview'], stdin=doc, timeout=300, under=READ_ONLY)

    def set_mood(self, doc: dict) -> dict:
        """Change the mood now; the guest applies it to running sessions (needs a provisioned guest)."""
        self._upload()
        return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/provision.py', 'mood'],
                                     stdin=json.dumps(doc), timeout=300))

    def restore(self, action: str, request: dict) -> dict:
        """'apply' copies from the attached transfer disk and swaps, 'undo' swaps back (guest/restore.py)."""
        self._upload()
        try:
            return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/restore.py', action],
                                         stdin=json.dumps(request), timeout=24 * 3600))
        except RemoteError as exc:
            try:
                detail = _json(exc.stdout).get('error')
            except RemoteError:
                detail = None
            raise RemoteError(detail or str(exc), exc.stdout, exc.returncode) from None

    def reload(self, request: dict) -> dict:
        """Fetch left out files again, each person's with their own rights (guest/reload.py)."""
        self._upload()
        return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/reload.py', 'collect'],
                                     stdin=json.dumps(request), timeout=48 * 3600))

    def transfer_mounted(self) -> bool:
        return bool(self.runner.run(['sh', '-c', 'grep -s " /run/ws-restore " /proc/mounts || true']).strip())

    def stocktake(self, request: dict) -> dict:
        """What a backup would take and leave out (guest/stocktake.py); reads only."""
        self._upload()
        return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/stocktake.py', 'collect'],
                                     stdin=json.dumps(request), timeout=6 * 3600))

    def set_console(self, user: str, force: bool = False) -> dict:
        """Give the GPU console to USER now (the guest ends the current console session)."""
        self._upload()
        return self._plain(['console', user, *(['--force'] if force else [])], timeout=180)

    def set_dynamic(self, name: str, items: list[dict]) -> dict:
        """Store a dynamic bookmark list in the guest (Chrome's policy is rendered again)."""
        self._upload()
        return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/provision.py', 'dynamic', name],
                                     stdin=json.dumps(items), timeout=120))

    def busy(self) -> dict:
        """Who is being served a picture right now (provision.py busy)."""
        return self._plain(['busy'], timeout=60)

    def health(self) -> dict:
        return _json(self.runner.run(['sudo', 'python3', '-B', f'{REMOTE_DIR}/guest/provision.py', 'health'], timeout=120))

    def _plain(self, args: list[str], stdin: str | None = None, timeout: float = 150,
               under: list[str] | None = None) -> dict:
        """Run a guest command; a failure raises with the guest's own sentence (its JSON error), not ssh noise."""
        self._upload()  # the guest may hold an older program than this command needs
        try:
            return _json(self.runner.run(['sudo', *(under or []), 'python3', '-B', f'{REMOTE_DIR}/guest/provision.py',
                                          *args], stdin=stdin, timeout=timeout))
        except RemoteError as exc:
            try:
                detail = _json(exc.stdout).get('error')
            except RemoteError:
                detail = None
            raise RemoteError(detail or str(exc), exc.stdout, exc.returncode) from None

    def sunshine_forget(self, name: str) -> dict:
        return self._plain(['sunshine-forget', name])

    def sunshine_accept(self, pin: str, name: str) -> dict:
        return self._plain(['sunshine-accept', name], stdin=pin + '\n')

    def keep_host_keys(self) -> None:
        """Before cloud-init sees changed data: it must not take the VM for new and renew its SSH host keys."""
        self.wait_ready()
        self._plain(['keep-host-keys'])

    def restart_pending(self) -> dict:
        """Restart everything an upgrade left waiting, whoever is connected."""
        return self._plain(['restart-pending'], timeout=600)

    def moonlight_list(self) -> dict:
        """Paired Moonlight clients, the console holder and whether Sunshine runs (answers while it is down)."""
        return self._plain(['moonlight-list'], timeout=60)

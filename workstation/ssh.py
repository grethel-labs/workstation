"""SSH to the host helper and to guests. Secrets travel on stdin, never in argv."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from .config import SecretRef


class RemoteError(RuntimeError):
    """A remote command failed; ``stdout`` keeps what it printed."""

    def __init__(self, message: str, stdout: str = '', returncode: int | None = None) -> None:
        super().__init__(message)
        self.stdout = stdout
        self.returncode = returncode


class SshRunner:
    def __init__(self, address: str, user: str, key: SecretRef, known_hosts: str | None, state_dir: Path) -> None:
        self.address = address
        self.user = user
        self.key = key
        self.known_hosts = known_hosts
        self.state_dir = Path(state_dir)

    def _argv(self, key_file: str, known_file: str, tool: str = 'ssh') -> list[str]:
        strict = 'yes' if self.known_hosts else 'accept-new'
        return [tool, '-i', key_file, '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                '-o', f'StrictHostKeyChecking={strict}', '-o', f'UserKnownHostsFile={known_file}',
                '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', '-o', 'LogLevel=ERROR']

    def _with_files(self, fn):
        with tempfile.TemporaryDirectory(prefix='ws-ssh-') as tmp:
            if self.key.kind == 'file':
                key_file = self.key.value
            else:
                key_file = os.path.join(tmp, 'key')
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as f:
                    text = self.key.resolve()
                    f.write(text if text.endswith('\n') else text + '\n')
            if self.known_hosts:
                known_file = os.path.join(tmp, 'known_hosts')
                Path(known_file).write_text(self.known_hosts + '\n')
            else:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                known_file = str(self.state_dir / 'known_hosts')
            return fn(key_file, known_file)

    def _refused(self, stderr: str) -> str | None:
        """What to say when the other side's key is not the trusted one. It is never taken over here."""
        if 'Host key verification failed' not in stderr:
            return None
        remove = 'put the new key into known_hosts in the configuration' if self.known_hosts else \
            f'run: ssh-keygen -R {self.address} -f {self.state_dir / "known_hosts"}'
        return (f'{self.address}: Host key verification failed: it presents another SSH host key than the trusted one, '
                f'nothing was changed. Either the machine was set up again, or something else answers at this address. '
                f'On its console (Proxmox), compare: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub. '
                f'Only if it is the right machine, {remove}')

    def forget_host_key(self) -> None:
        """Drop the key trusted on first use for this address, e.g. after the VM was created anew."""
        if self.known_hosts:
            return  # a pinned key is the operator's to change
        known = self.state_dir / 'known_hosts'
        if not known.exists():
            return
        subprocess.run(['ssh-keygen', '-R', self.address, '-f', str(known)], capture_output=True, check=True)
        Path(str(known) + '.old').unlink(missing_ok=True)

    def run(self, command: list[str], stdin: str | None = None, timeout: float = 600) -> str:
        def go(key_file, known_file):
            argv = self._argv(key_file, known_file) + [f'{self.user}@{self.address}', shlex.join(command)]
            try:
                p = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RemoteError(f'{self.address}: {command[0]} did not finish within {int(timeout)} s') from None
            if p.returncode != 0:
                if p.returncode == 255 and (said := self._refused(p.stderr)):
                    raise RemoteError(said, p.stdout, p.returncode)
                tail = (p.stderr.strip() or p.stdout.strip())[-500:]
                raise RemoteError(f'{self.address}: {command[0]} failed ({p.returncode}): {tail}', p.stdout, p.returncode)
            return p.stdout
        return self._with_files(go)

    def copy(self, local: Path, remote: str, timeout: float = 300) -> None:
        def go(key_file, known_file):
            argv = self._argv(key_file, known_file, 'scp') + ['-r', '-q', str(local), f'{self.user}@{self.address}:{remote}']
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            if p.returncode != 0:
                if said := self._refused(p.stderr):
                    raise RemoteError(said)
                raise RemoteError(f'{self.address}: copy failed ({p.returncode}): {p.stderr.strip()[-500:]}')
        self._with_files(go)


class HostHelper:
    """Client of host/workstation-host over its restricted SSH key."""

    def __init__(self, runner: SshRunner) -> None:
        self.runner = runner

    def _call(self, *args: str, timeout: float = 600) -> dict:
        try:
            out = self.runner.run(list(args), timeout=timeout)
        except RemoteError as exc:
            try:
                detail = json.loads(exc.stdout.strip().splitlines()[-1])['error']
            except (ValueError, KeyError, IndexError, TypeError):
                raise exc from None
            raise RemoteError(f'host helper: {detail}', exc.stdout) from None
        try:
            return json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except ValueError:
            raise RemoteError(f'host helper: answer is not JSON: {out[-200:]}') from None

    def snap_attach(self, vmid: int, reader_vmid: int, name: str) -> dict:
        return self._call('snap-attach', str(vmid), str(reader_vmid), name)

    def snap_detach(self, reader_vmid: int) -> dict:
        return self._call('snap-detach', str(reader_vmid))

    def snap_recover(self, vmid: int) -> dict:
        return self._call('snap-recover', str(vmid))

    def facts(self) -> dict:
        return self._call('facts')

    def prepare(self) -> dict:
        return self._call('prepare', timeout=1800)

    def gpu(self, vmid: int, profile: str, hostmem_mib: int, screens: int, display: str = 'headless',
            resolution: str | None = None) -> dict:
        extra = [display, resolution] if display == 'spice' else []
        return self._call('gpu', str(vmid), profile, str(hostmem_mib), str(screens), *extra)

    def usb(self, vmid: int, devices: list[str]) -> dict:
        return self._call('usb', str(vmid), ','.join(devices) or 'none')

    def kiosk_set(self, address: str, connectors: list[str], resolution: str, fps: int, mode: str = 'stream',
                  vmid: int | None = None) -> dict:
        extra = ['direct', str(vmid)] if mode == 'direct' else []
        return self._call('kiosk', 'set', address, ','.join(connectors), resolution, str(fps), *extra)

    def kiosk_off(self) -> dict:
        return self._call('kiosk', 'off')

    def kiosk_status(self) -> dict:
        return self._call('kiosk', 'status')

    def kiosk_pair(self, address: str, pin: str) -> dict:
        return self._call('kiosk', 'pair', address, pin)

    def kiosk_pair_status(self, address: str) -> str:
        return self._call('kiosk', 'pair-status', address).get('pairing', 'none')

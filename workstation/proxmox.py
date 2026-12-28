"""Proxmox VE API client with an API token; TLS always verified (CA file or pinned cert)."""
from __future__ import annotations

import hashlib
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Defaults, Provisioning, Proxmox, Workstation
from .network import network_options

VIRGL_VGA = 'virtio-gl,memory=256'


class PveError(RuntimeError):
    """A Proxmox API call failed."""


def _fingerprint(der: bytes) -> str:
    digest = hashlib.sha256(der).hexdigest().upper()
    return ':'.join(digest[i:i + 2] for i in range(0, 64, 2))


class ProxmoxClient:
    def __init__(self, cfg: Proxmox, timeout: float = 30) -> None:
        self.cfg = cfg
        self.timeout = timeout
        self._ctx: ssl.SSLContext | None = None
        parsed = urllib.parse.urlsplit(cfg.url)
        self._host = parsed.hostname or ''
        self._port = parsed.port or 8006

    # --- transport -------------------------------------------------------------------

    def _context(self) -> ssl.SSLContext:
        if self._ctx is not None:
            return self._ctx
        if self.cfg.tls_ca:
            ctx = ssl.create_default_context(cafile=self.cfg.tls_ca)
        else:
            try:
                pem = ssl.get_server_certificate((self._host, self._port), timeout=self.timeout)
            except OSError as exc:
                raise PveError(f'cannot reach {self.cfg.url}: {exc}') from None
            seen = _fingerprint(ssl.PEM_cert_to_DER_cert(pem))
            if seen != self.cfg.tls_fingerprint:
                raise PveError(f'certificate of {self.cfg.url} has fingerprint {seen}, '
                               f'expected {self.cfg.tls_fingerprint}; nothing was sent')
            # Trust exactly this pinned certificate. Its name may not match the address used,
            # so the name check is replaced by the fingerprint check above and below.
            ctx = ssl.create_default_context(cadata=pem)
            ctx.check_hostname = False
            # Proxmox's API certificate is signed by the cluster CA; trust the leaf alone.
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        self._ctx = ctx
        return ctx

    def _check_peer(self, resp: Any) -> None:
        if self.cfg.tls_ca:
            return
        sock = getattr(getattr(getattr(resp, 'fp', None), 'raw', None), '_sock', None)
        if isinstance(sock, ssl.SSLSocket):
            der = sock.getpeercert(binary_form=True)
            if der is not None and _fingerprint(der) != self.cfg.tls_fingerprint:
                raise PveError('certificate changed during the connection')

    def request(self, method: str, path: str, data: dict | None = None, params: dict | None = None) -> Any:
        url = f'{self.cfg.url}/api2/json{path}'
        if params:
            url += '?' + urllib.parse.urlencode(params)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header('Authorization', f'PVEAPIToken={self.cfg.token_id}={self.cfg.token_secret.resolve()}')
        if body is not None:
            req.add_header('Content-Type', 'application/x-www-form-urlencoded')
        try:
            with urllib.request.urlopen(req, context=self._context(), timeout=self.timeout) as resp:
                self._check_peer(resp)
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            raise PveError(f'{method} {path}: HTTP {exc.code} {exc.reason}') from None
        except (urllib.error.URLError, socket.timeout, ssl.SSLError, ConnectionError) as exc:
            reason = getattr(exc, 'reason', exc)
            raise PveError(f'{method} {path}: {reason}') from None
        try:
            return json.loads(payload or b'{}').get('data')
        except ValueError:
            raise PveError(f'{method} {path}: answer is not JSON') from None

    def get(self, path: str, **params: Any) -> Any:
        return self.request('GET', path, params=params or None)

    def post(self, path: str, **data: Any) -> Any:
        return self.request('POST', path, data=data)

    def put(self, path: str, **data: Any) -> Any:
        return self.request('PUT', path, data=data)

    def delete(self, path: str, **params: Any) -> Any:
        return self.request('DELETE', path, params=params or None)

    def wait(self, upid: str, timeout: float = 900) -> None:
        node = self.cfg.node
        quoted = urllib.parse.quote(upid, safe='')
        deadline = time.monotonic() + timeout
        while True:
            st = self.get(f'/nodes/{node}/tasks/{quoted}/status') or {}
            if st.get('status') == 'stopped':
                if st.get('exitstatus') != 'OK':
                    raise PveError(f'task {upid} failed: {st.get("exitstatus")}')
                return
            if time.monotonic() > deadline:
                raise PveError(f'task {upid} did not finish within {int(timeout)} s')
            time.sleep(1)

    def _task(self, result: Any, timeout: float = 900) -> None:
        if isinstance(result, str) and result.startswith('UPID:'):
            self.wait(result, timeout)

    # --- VMs -------------------------------------------------------------------------

    def _vm(self, vmid: int) -> str:
        return f'/nodes/{self.cfg.node}/qemu/{int(vmid)}'

    def vm(self, vmid: int) -> dict | None:
        """Current status, or None when the VM does not exist."""
        try:
            return self.get(f'{self._vm(vmid)}/status/current')
        except PveError as exc:
            if 'HTTP 500' in str(exc) or 'HTTP 404' in str(exc):
                return None
            raise

    def vm_config(self, vmid: int) -> dict:
        return self.get(f'{self._vm(vmid)}/config') or {}

    def create_vm(self, ws: Workstation, defaults: Defaults, prov: Provisioning) -> None:
        params = {
            'vmid': ws.vmid, 'name': ws.name, 'cores': ws.cores, 'memory': ws.memory_mib,
            'cpu': 'host', 'machine': 'q35', 'ostype': 'l26', 'scsihw': 'virtio-scsi-pci',
            'scsi0': f'{defaults.storage}:0,import-from={defaults.image}',
            'ide2': f'{defaults.storage}:cloudinit', 'boot': 'order=scsi0',
            **network_options(ws),  # net<i>, ipconfig<i>, nameserver
            'ciuser': 'wsadmin',
            # Proxmox expects this value URL-encoded once more inside the form field.
            'sshkeys': urllib.parse.quote(prov.ssh_public_key, safe=''),
            'agent': 'enabled=1', 'serial0': 'socket', 'tags': 'workstation', 'vga': VIRGL_VGA,
        }
        if ws.reserved_cores is not None:
            params['cpuunits'] = 1000 * ws.reserved_cores  # a weight; Proxmox's default is 100
        if ws.memory_min_mib is not None:
            params['balloon'] = ws.memory_min_mib
        self._task(self.post(f'/nodes/{self.cfg.node}/qemu', **params))
        self._task(self.put(f'{self._vm(ws.vmid)}/resize', disk='scsi0', size=f'{ws.disk_gib}G'))

    def create(self, **params: Any) -> None:
        self._task(self.post(f'/nodes/{self.cfg.node}/qemu', **params))

    def set_config(self, vmid: int, **options: Any) -> None:
        self._task(self.post(f'{self._vm(vmid)}/config', **options))

    def resize_disk(self, vmid: int, slot: str, size_gib: int) -> None:
        self._task(self.put(f'{self._vm(vmid)}/resize', disk=slot, size=f'{size_gib}G'))

    def move_disk(self, vmid: int, slot: str, target_vmid: int, target_slot: str) -> None:
        """Give a disk to another VM (a rename of the volume, no copy). Both VMs must be stopped or the disk detached."""
        self._task(self.post(f'{self._vm(vmid)}/move_disk', disk=slot, **{'target-vmid': target_vmid, 'target-disk': target_slot}))

    def create_holder(self, vmid: int, name: str) -> None:
        """A VM that is only a configuration: it owns the data volumes of a destroyed workstation until they return."""
        self._task(self.post(f'/nodes/{self.cfg.node}/qemu', vmid=vmid, name=name, memory=128, cores=1, ostype='l26',
                             scsihw='virtio-scsi-pci', tags='workstation-data', onboot=0))

    def start(self, vmid: int) -> None:
        self._task(self.post(f'{self._vm(vmid)}/status/start'), timeout=300)

    def shutdown(self, vmid: int, timeout: int = 120) -> None:
        self._task(self.post(f'{self._vm(vmid)}/status/shutdown', timeout=timeout, forceStop=1), timeout=timeout + 60)

    def destroy(self, vmid: int) -> None:
        self._task(self.delete(self._vm(vmid), purge=1, **{'destroy-unreferenced-disks': 1}))

    def storages(self) -> list[dict]:
        return self.get('/storage') or []

    def thin_pools(self) -> list[dict]:
        """The LVM thin pools of the node with their data and metadata use (needs Sys.Audit)."""
        return self.get(f'/nodes/{self.cfg.node}/disks/lvmthin') or []

    # --- snapshots for backups ---------------------------------------------------------

    def snapshots(self, vmid: int) -> list[dict]:
        return self.get(f'{self._vm(vmid)}/snapshot') or []

    def snapshot(self, vmid: int, name: str, description: str) -> str:
        """Start a snapshot of all disks without memory and return the task; the guest agent freezes the guest."""
        return self.post(f'{self._vm(vmid)}/snapshot', snapname=name, description=description, vmstate=0)

    def delete_snapshot(self, vmid: int, name: str) -> None:
        self._task(self.delete(f'{self._vm(vmid)}/snapshot/{name}'), timeout=3600)

    def _task_path(self, upid: str) -> str:
        return f'/nodes/{self.cfg.node}/tasks/{urllib.parse.quote(upid, safe="")}'

    def task_running(self, upid: str) -> bool:
        return (self.get(f'{self._task_path(upid)}/status') or {}).get('status') != 'stopped'

    def task_log(self, upid: str) -> str:
        return '\n'.join(line.get('t', '') for line in self.get(f'{self._task_path(upid)}/log', limit=500) or [])

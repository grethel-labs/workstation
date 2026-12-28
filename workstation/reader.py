"""The reader VM: the only machine that holds the repository's password and reaches the repository.

It is one VM of a fixed VMID. Its system disk is made from the cloud image for every run and deleted after it;
a small cache disk (no secrets) stays with the stopped VM. Before anything secret arrives, its firewall closes
everything except the repository, name resolution and SSH from the caller."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import ipaddress
import json
import secrets
import socket
import time
import urllib.parse
from pathlib import Path

from . import stop, tools
from .config import Config, Repository
from .guest import Guest
from .ssh import RemoteError, SshRunner

TAG = 'ws-reader'
CACHE_SERIAL = 'ws-cache'
SCRIPT = Path(__file__).resolve().parents[1] / 'reader' / 'run.py'
INSTALL = '/usr/local/lib/ws-reader/run.py'
POINT = '/usr/local/lib/ws-reader/point.py'
VERIFY = '/usr/local/lib/ws-reader/verify.py'
SYSTEM_GIB, CACHE_GIB, MEMORY_MIB, CORES = 8, 8, 2048, 2


class ReaderError(RuntimeError):
    """The reader VM cannot be used."""


def nft_rules(targets: list[tuple[str, int]], dns: list[str], ssh_from: str) -> str:
    def family(address: str) -> str:
        return 'ip6' if ipaddress.ip_network(address, strict=False).version == 6 else 'ip'

    out = [f'{family(a)} daddr {a} tcp dport {port} accept' for a, port in targets]
    out += [f'{family(a)} daddr {a} {proto} dport 53 accept' for a in dns for proto in ('udp', 'tcp')]
    lines = ['flush ruleset', 'table inet ws_reader {',
             '  chain input {', '    type filter hook input priority 0; policy drop;',
             '    iif lo accept', '    ct state established,related accept',
             f'    {family(ssh_from)} saddr {ssh_from} tcp dport 22 accept', '  }',
             '  chain output {', '    type filter hook output priority 0; policy drop;',
             '    oif lo accept', '    ct state established,related accept',
             *(f'    {x}' for x in out), '  }',
             '  chain forward {', '    type filter hook forward priority 0; policy drop;', '  }', '}']
    return '\n'.join(lines) + '\n'


def owner(state: Path) -> str:
    """Who a reader VM belongs to: this machine and this state directory."""
    try:
        machine = Path('/etc/machine-id').read_text().strip()
    except OSError:
        machine = socket.gethostname()
    return hashlib.sha256(f'{machine}:{state.resolve()}'.encode()).hexdigest()[:16]


def owner_of(conf: dict) -> str | None:
    """The caller named in a reader VM's description; None on one made before that was written."""
    words = urllib.parse.unquote(str(conf.get('description', ''))).split()
    return words[1] if len(words) == 2 and words[0] == 'owner' else None


@contextlib.contextmanager
def lock(state: Path):
    """Held while a run of this state directory uses the reader VM; raises BlockingIOError when another does."""
    state.mkdir(parents=True, exist_ok=True)
    with open(state / 'reader.lock', 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Session:
    def __init__(self, runner, repository: Repository, mark: str, state: Path | None = None) -> None:
        self.state = state  # of this caller; the recovery process beside a snapshot needs it
        self.runner = runner
        self.repository = repository
        self.snapshot_name = f'ws-backup-{mark.removeprefix("ws-reader-")[:16]}'  # the helper checks this pair
        self._mounted: list[str] = []

    def mount_snapshots(self, names: list[str], tries: int = 30) -> list[str]:
        """Mount the attached snapshot disks read-only as /ws/<name>."""
        found = self._disks([f'ws-snap-{n}' for n in names], tries)
        for name in names:
            device, target = found[f'ws-snap-{name}'], f'/ws/{name}'
            try:
                self.runner.run(['sudo', 'mount', '-m', '-o', 'ro,nosuid,nodev,noexec', device, target])
            except RemoteError:  # a snapshot without freeze has an open journal, which a read-only disk cannot replay
                self.runner.run(['sudo', 'mount', '-m', '-o', 'ro,noload,nosuid,nodev,noexec', device, target])
            self._mounted.append(target)
        return names

    def _disks(self, serials: list[str], tries: int = 30) -> dict[str, str]:
        for attempt in range(tries):
            disks = json.loads(self.runner.run(['lsblk', '-J', '-d', '-o', 'PATH,SERIAL']) or '{}')
            found = {d.get('serial'): d['path'] for d in disks.get('blockdevices', [])}
            if all(s in found for s in serials):
                return found
            if attempt < tries - 1:
                time.sleep(1)
        raise ReaderError(f'the disks did not appear in the reader: {", ".join(serials)}')

    def transfer(self, includes: list[str]) -> None:
        """Make and mount the transfer disk of a restore as /transfer and write the list of wanted paths."""
        device = self._disks(['ws-restore'])['ws-restore']
        self.runner.run(['sudo', 'mkfs.ext4', '-q', '-F', device], timeout=600)
        self.runner.run(['sudo', 'mount', '-m', '-o', 'nosuid,nodev,noexec', device, '/transfer'])
        self._mounted.append('/transfer')
        self.runner.run(['sudo', 'python3', '-B', POINT], stdin=json.dumps({'include': includes}))

    def verify(self, request: dict) -> dict:
        """Check what was restored to /transfer (reader/verify.py), as nobody: the files may be hostile. Nothing
        that needs the repository's password may follow."""
        self.runner.run(['sudo', 'chown', '-R', '-h', 'nobody:nogroup', '/transfer/ws'], timeout=3600)
        self.runner.run(['sudo', 'chmod', '-R', 'u+rwX', '/transfer/ws'], timeout=3600)
        out = self.runner.run(['sudo', 'setpriv', '--reuid=nobody', '--regid=nogroup', '--clear-groups', '--no-new-privs',
                               'python3', '-B', VERIFY], stdin=json.dumps(request), timeout=6 * 3600)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RemoteError('reader: the answer is not JSON') from None

    def now(self) -> int:
        """The reader's clock: it follows the host's, not this machine's."""
        return int(self.runner.run(['date', '+%s']))

    def unmount(self) -> None:
        while self._mounted:
            self.runner.run(['sudo', 'umount', self._mounted[-1]], timeout=3600)  # writes out what is still in memory
            self._mounted.pop()

    def prepare_point(self, request: dict) -> dict:
        """Verify the exclusions against the mounted snapshot and write /ws-meta (reader/point.py)."""
        out = self.runner.run(['sudo', 'python3', '-B', POINT], stdin=json.dumps(request), timeout=3600)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RemoteError('reader: the answer is not JSON') from None

    def restic(self, args: list[str], password: str, timeout: float = 1800, sum: bool = False) -> dict:
        """One restic call: {'code', 'stdout', 'stderr'}. Everything secret goes on stdin."""
        r = self.repository
        env = {'RESTIC_REPOSITORY': r.url, 'RESTIC_PASSWORD': password, 'RESTIC_CACHE_DIR': '/cache',
               **{k: v.resolve() for k, v in r.env.items()}}
        files, options = {}, []
        if r.kind == 'sftp':
            files = {'ssh_key': r.ssh_key.resolve(), 'known_hosts': r.known_host}
            options = ['-o', 'sftp.args=-i {dir}/ssh_key -o UserKnownHostsFile={dir}/known_hosts '
                             '-o StrictHostKeyChecking=yes -o BatchMode=yes -o IdentitiesOnly=yes']
        if r.kind == 'rclone':
            files = {'rclone.conf': r.rclone_config.resolve()}
            env['RCLONE_CONFIG'] = '{dir}/rclone.conf'
        if r.ca_cert is not None:
            files['ca.pem'] = r.ca_cert.resolve()
            if r.kind == 'rclone':
                env['RCLONE_CA_CERT'] = '{dir}/ca.pem'
            else:
                options = ['--cacert', '{dir}/ca.pem']
        out = self.runner.run(['sudo', 'python3', '-B', INSTALL],
                              stdin=json.dumps({'env': env, 'files': files, 'args': [*options, *args],
                                                **({'sum': True} if sum else {})}), timeout=timeout)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RemoteError('reader: the answer is not JSON') from None


def drop_system(pve, vmid: int) -> None:
    conf = pve.vm_config(vmid)
    if 'scsi0' not in conf:
        return
    volume = conf['scsi0'].split(',')[0]
    pve.set_config(vmid, delete='scsi0')
    for key, value in pve.vm_config(vmid).items():
        if key.startswith('unused') and value.split(',')[0] == volume:
            pve.set_config(vmid, delete=key)


def _prepare_vm(cfg: Config, pve, me: str, leftovers=None) -> str:
    """A stopped reader VM with a fresh system disk from the cloud image; returns the mark written into it."""
    r, d = cfg.backup_reader, cfg.defaults
    status = pve.vm(r.vmid)
    if status is not None:
        conf = pve.vm_config(r.vmid)
        if TAG not in conf.get('tags', '').replace(';', ',').split(','):
            raise ReaderError(f'VM {r.vmid} (backup_reader.vmid) is not a backup reader (tag {TAG}); not touched')
        if status.get('status') == 'running':  # we hold the lock, so this is what a killed run of ours left
            if owner_of(conf) not in (None, me):
                raise ReaderError(f'VM {r.vmid} runs for another caller of this service and is left alone; if its run '
                                  f'is over for certain, stop the VM and run again')
            pve.shutdown(r.vmid)
    if leftovers is not None:  # under the lock, with the reader off: what a killed run left attached
        leftovers()
    if status is not None:
        drop_system(pve, r.vmid)
    net = f'virtio,bridge={r.bridge}' + (f',tag={r.vlan}' if r.vlan else '')
    system = f'{d.storage}:0,import-from={d.image}'
    mark = f'ws-reader-{secrets.token_hex(16)}'  # only the VM Proxmox makes now learns it
    settings = {'memory': MEMORY_MIB, 'cores': CORES, 'cpu': 'host', 'ostype': 'l26', 'scsihw': 'virtio-scsi-pci',
                'net0': net, 'ipconfig0': f'ip={r.ip},gw={r.gateway}', 'nameserver': ' '.join(r.dns),
                'ciuser': 'wsadmin', 'sshkeys': urllib.parse.quote(f'{cfg.provisioning.ssh_public_key.strip()} {mark}', safe=''),
                'ciupgrade': 0, 'serial0': 'socket', 'onboot': 0, 'tags': TAG, 'description': f'owner {me}'}
    if status is None:
        pve.create(vmid=r.vmid, name=TAG, scsi0=system, scsi1=f'{d.storage}:{CACHE_GIB},serial=ws-cache',
                   ide2=f'{d.storage}:cloudinit', boot='order=scsi0', **settings)
    else:
        pve.set_config(r.vmid, **settings, scsi0=system, boot='order=scsi0')
    pve.resize_disk(r.vmid, 'scsi0', SYSTEM_GIB)
    return mark


def _prepare_guest(cfg: Config, repository: Repository, runner, programs: dict[str, Path]) -> None:
    targets = []
    for host, port in repository.targets:
        if '/' in host:
            targets.append((host, port))
            continue
        found = runner.run(['getent', 'ahosts', host], timeout=60)
        addresses = sorted({line.split()[0] for line in found.splitlines() if line.split()})
        if not addresses:
            raise ReaderError(f'the reader cannot resolve {host}')
        targets += [(a, port) for a in addresses]
        if host not in addresses:  # pin the name to what the firewall lets through
            runner.run(['sudo', 'tee', '-a', '/etc/hosts'], stdin=''.join(f'{a} {host}\n' for a in addresses))
    runner.run(['sudo', 'nft', '-f', '-'], stdin=nft_rules(targets, cfg.backup_reader.dns,
                                                           cfg.provisioning.source_network))
    for name, path in programs.items():
        runner.copy(path, f'/tmp/{name}', timeout=900)
        runner.run(['sudo', 'install', '-m', '0755', f'/tmp/{name}', f'/usr/local/bin/{name}'])
    for script, target in ((SCRIPT, INSTALL), (SCRIPT.with_name('point.py'), POINT),
                           (SCRIPT.with_name('verify.py'), VERIFY)):
        runner.copy(script, f'/tmp/{script.name}')
        runner.run(['sudo', 'install', '-D', '-m', '0644', f'/tmp/{script.name}', target])
    disks = json.loads(runner.run(['lsblk', '-J', '-d', '-o', 'PATH,SERIAL']) or '{}').get('blockdevices', [])
    device = next((d['path'] for d in disks if d.get('serial') == CACHE_SERIAL), None)
    if device is None:
        raise ReaderError(f'the reader has no disk with serial {CACHE_SERIAL}; remove VM {cfg.backup_reader.vmid} and run again')
    try:
        runner.run(['sudo', 'blkid', device])
    except RemoteError:  # a new cache disk
        runner.run(['sudo', 'mkfs.ext4', '-q', '-L', CACHE_SERIAL, device])
    runner.run(['sudo', 'mount', '-m', '-o', 'nosuid,nodev,noexec', device, '/cache'])


@contextlib.contextmanager
def session(cfg: Config, pve, repository: Repository, runner, state: Path, tools_fetch=tools.fetch, leftovers=None):
    """A sealed reader VM for one repository; its system disk is deleted afterwards, whatever happens."""
    held = lock(state)
    try:
        held.__enter__()
    except BlockingIOError:
        raise ReaderError('another run is using the reader VM') from None
    try:
        names = ['restic', 'rclone'] if repository.kind == 'rclone' else ['restic']
        programs = tools_fetch(names, state / 'tools')
        mark = _prepare_vm(cfg, pve, owner(state), leftovers)
        vmid = cfg.backup_reader.vmid
        try:
            pve.start(vmid)
            runner.forget_host_key()
            Guest(runner).wait_ready()
            # The host key was trusted on first use, and another machine could have taken the address. It cannot
            # know the mark, and it cannot log in to the real reader to ask for it.
            if mark not in runner.run(['cat', '.ssh/authorized_keys'], timeout=60):
                raise ReaderError(f'{cfg.backup_reader.ip}: this is not the reader VM that was just made; nothing was sent')
            _prepare_guest(cfg, repository, runner, programs)
            yield Session(runner, repository, mark, state)
        finally:
            with stop.finishing():
                if (pve.vm(vmid) or {}).get('status') == 'running':
                    pve.shutdown(vmid)
                drop_system(pve, vmid)
    finally:
        held.__exit__(None, None, None)


def runner_for(cfg: Config, state: Path) -> SshRunner:
    return SshRunner(cfg.backup_reader.ip.split('/')[0], 'wsadmin', cfg.provisioning.ssh_key, None, state)

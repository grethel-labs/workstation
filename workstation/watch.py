"""Beside a run that takes a snapshot: if the run dies, release the VM once no task works on it, then stop its
reader, take the disks from it and remove the snapshot, so that it does not grow until the next run.

It waits on its standard input. The run writes "done" when the VM is free; the input ending without it means the
run is gone. It runs in a unit of its own where systemd allows, so that stopping the run's unit does not stop it."""
from __future__ import annotations

import argparse
import os
import select
import shutil
import subprocess
import sys
import syslog
import time
from pathlib import Path

from . import reader, snapshot
from .config import Config, ConfigError, Workstation, load_config
from .proxmox import ProxmoxClient, PveError
from .ssh import HostHelper, RemoteError, SshRunner

ROOT = Path(__file__).resolve().parents[1]
NOT_LOCKED_LOOKS, ERROR_TRIES, WAIT = 3, 30, 10
HOLD_TRIES = 24 * 360  # a day of waiting for the run that holds the reader


def follow(stdin, recover, cleanup, hold, sleep=time.sleep) -> None:
    """Act only for a run that is gone: its input ended without "done" and nobody holds the reader's lock. A run
    that is merely slow or stopped keeps the lock, and a run that came after it cleans up itself."""
    if stdin.readline().strip() == 'done':
        return
    for _ in range(HOLD_TRIES):
        try:
            with hold():
                _recover(recover, sleep)
                _again(cleanup, sleep)
            return
        except BlockingIOError:
            sleep(WAIT)


def _recover(recover, sleep) -> None:
    looks = errors = 0
    while looks < NOT_LOCKED_LOOKS and errors < ERROR_TRIES:
        try:
            answer = recover()
        except (RemoteError, ConfigError) as exc:
            errors += 1
            syslog.syslog(f'workstation: recovering a VM failed: {exc}')
        else:
            if answer.get('recovered'):
                syslog.syslog(f'workstation: released VM {answer.get("vmid")} after a run ended during its snapshot')
                if answer.get('left_volumes'):
                    syslog.syslog(f'workstation: volumes left behind: {", ".join(answer["left_volumes"])}')
                return
            if answer.get('reason') != 'a task is still running':
                looks += 1
        sleep(WAIT)


def _again(cleanup, sleep) -> None:
    for _ in range(ERROR_TRIES):
        try:
            cleanup()
            return
        except (RemoteError, ConfigError, PveError, snapshot.SnapshotError) as exc:
            syslog.syslog(f'workstation: cleaning up after a run failed: {exc}')
            sleep(WAIT)


def tidy(cfg: Config, pve, host, ws: Workstation, name: str, me: str) -> None:
    """Give back what a dead run held: the running reader, the disks on it, the snapshot."""
    if name not in snapshot.names(pve, ws.vmid):
        return
    vmid = cfg.backup_reader.vmid
    status = (pve.vm(vmid) or {}).get('status')
    theirs = status == 'running' and reader.owner_of(pve.vm_config(vmid)) not in (None, me)
    if status is not None and not theirs:
        if status == 'running':
            pve.shutdown(vmid)
        host.snap_detach(vmid)
        reader.drop_system(pve, vmid)
    pve.delete_snapshot(ws.vmid, name)
    syslog.syslog(f'workstation: removed the snapshot of VM {ws.vmid} that a run left behind')


class Watcher:
    def __init__(self, process: subprocess.Popen) -> None:
        self.process = process

    def done(self) -> None:
        try:
            self.process.stdin.write('done\n')
            self.process.stdin.close()
            self.process.wait(timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            pass  # it will find the VM free and end on its own


def _spawn(argv: list[str], **kw) -> subprocess.Popen | None:
    """Start it and wait for its "ready"."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, cwd=ROOT, **kw)
    except OSError:
        return None
    if select.select([p.stdout], [], [], 20)[0] and p.stdout.readline().strip() == 'ready':
        return p
    p.kill()
    p.wait()
    return None


def start(cfg: Config, ws: Workstation, name: str, state: Path) -> Watcher:
    argv = [sys.executable, '-B', '-m', 'workstation.watch', '--config', str(Path(cfg.path).resolve()),
            '--vmid', str(ws.vmid), '--snapshot', name, '--state', str(state.resolve())]
    process = None
    # A unit of its own does not get this process's environment, so only secrets kept in files work there.
    secrets = (cfg.proxmox.host_channel.key, cfg.proxmox.token_secret)
    if all(x.kind == 'file' for x in secrets) and shutil.which('systemd-run'):
        user = [] if os.geteuid() == 0 else ['--user']
        process = _spawn(['systemd-run', *user, '--pipe', '--quiet', '--collect',
                          f'--working-directory={ROOT}', *argv])
    process = process or _spawn(argv, start_new_session=True)
    if process is None:
        raise RemoteError('the recovery process beside the snapshot did not start; no snapshot was taken')
    return Watcher(process)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--vmid', type=int, required=True)
    parser.add_argument('--snapshot', required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    cfg = load_config(args.config)
    channel = cfg.proxmox.host_channel
    host = HostHelper(SshRunner(channel.address, 'root', channel.key, channel.known_host, args.state))
    ws = next(w for w in cfg.workstations if w.vmid == args.vmid)
    print('ready', flush=True)
    follow(sys.stdin, lambda: host.snap_recover(args.vmid),
           lambda: tidy(cfg, ProxmoxClient(cfg.proxmox), host, ws, args.snapshot, reader.owner(args.state)),
           lambda: reader.lock(args.state))


if __name__ == '__main__':
    main()

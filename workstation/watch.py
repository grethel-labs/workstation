"""Beside a run that takes a snapshot: if the run dies, release the VM once no task works on it.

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

from .config import Config, ConfigError, Workstation, load_config
from .ssh import HostHelper, RemoteError, SshRunner

ROOT = Path(__file__).resolve().parents[1]
NOT_LOCKED_LOOKS, ERROR_TRIES, WAIT = 3, 30, 10


def follow(stdin, recover, sleep=time.sleep) -> None:
    if stdin.readline().strip() == 'done':
        return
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


def start(cfg: Config, ws: Workstation) -> Watcher:
    argv = [sys.executable, '-B', '-m', 'workstation.watch', '--config', str(Path(cfg.path).resolve()),
            '--vmid', str(ws.vmid)]
    process = None
    # A unit of its own does not get this process's environment, so only a key in a file works there.
    if cfg.proxmox.host_channel.key.kind == 'file' and shutil.which('systemd-run'):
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
    args = parser.parse_args()
    cfg = load_config(args.config)
    channel = cfg.proxmox.host_channel
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'workstation' / cfg.environment
    host = HostHelper(SshRunner(channel.address, 'root', channel.key, channel.known_host, state))
    print('ready', flush=True)
    follow(sys.stdin, lambda: host.snap_recover(args.vmid))


if __name__ == '__main__':
    main()

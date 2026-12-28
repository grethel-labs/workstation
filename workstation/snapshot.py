"""The snapshot a backup reads: taken by Proxmox, attached read-only to the reader VM, removed afterwards.

A snapshot task is never stopped from here. If a task dies while the guest is frozen, the VM stays halted and
locked; the host helper's snap-recover releases it, from this run or from the watcher beside it."""
from __future__ import annotations

import contextlib
import re
import sys

from . import stop, watch
from .config import Config, Workstation
from .proxmox import PveError
from .ssh import RemoteError

NAME_RE = re.compile(r'ws-backup-[0-9a-f]{16}')  # the helper's form; anything else is somebody's own
DESCRIPTION = 'workstation backup; removed by the run that made it'
TAKE_TIMEOUT = 6 * 3600
FREEZE_FAILED = re.compile(r'fsfreeze-freeze.*(fail|problem|error|timeout)|guest agent is not running', re.I)


class SnapshotError(RuntimeError):
    """The snapshot could not be taken or cleared."""


def names(pve, vmid: int) -> list[str]:
    """The snapshots this service made: its form of name and, when Proxmox returns one, its description."""
    return [s['name'] for s in pve.snapshots(vmid) if NAME_RE.fullmatch(s['name'])
            and str(s.get('description', DESCRIPTION)).strip() == DESCRIPTION]


def _locked(pve, vmid: int) -> bool:
    return str(pve.vm_config(vmid).get('lock', '')).startswith('snapshot')


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _release(host, ws: Workstation, warn) -> dict:
    answer = host.snap_recover(ws.vmid)
    if answer.get('left_volumes'):
        warn(f'{ws.name}: the removed snapshot left volumes behind, remove them on the host: '
             f'{", ".join(answer["left_volumes"])}')
    return answer


def clear(cfg: Config, pve, host, ws: Workstation, warn=_say) -> None:
    """Remove what an earlier run left: a halted VM, disks on the reader, snapshots. The reader must be off
    (reader.session(leftovers=...) calls it so)."""
    if _locked(pve, ws.vmid):
        answer = _release(host, ws, warn)
        if not answer.get('recovered'):
            raise SnapshotError(f'{ws.name}: the VM is locked and was not released: {answer.get("reason")}')
    host.snap_detach(cfg.backup_reader.vmid)
    for name in names(pve, ws.vmid):
        pve.delete_snapshot(ws.vmid, name)


def _take(pve, host, ws: Workstation, name: str, again: bool = True) -> bool:
    """Take the snapshot; True when the guest's file systems were frozen for it (or it did not run)."""
    upid = pve.snapshot(ws.vmid, name, DESCRIPTION)
    try:
        pve.wait(upid, timeout=TAKE_TIMEOUT)
    except PveError as exc:
        if pve.task_running(upid):
            raise SnapshotError(f'{ws.name}: the snapshot task still runs and is left to finish: {exc}') from None
        if _locked(pve, ws.vmid):
            _release(host, ws, _say)
        elif again and 'snapshot already started' in str(exc):  # left in QEMU by a task that was killed;
            return _take(pve, host, ws, name, again=False)      # this failed try has just cleared it
        raise SnapshotError(f'{ws.name}: the snapshot failed: {exc}') from None
    return not FREEZE_FAILED.search(pve.task_log(upid))


@contextlib.contextmanager
def disks(cfg: Config, pve, host, ws: Workstation, session, guest, watcher=watch.start):
    """A snapshot of the data disks, mounted read-only in the reader as /ws/<name>."""
    name, vmid = session.snapshot_name, ws.vmid
    running = (pve.vm(vmid) or {}).get('status') == 'running'
    watching = watcher(cfg, ws, name, session.state)
    try:
        if running:
            guest.quiesce('prepare')
        try:
            frozen = _take(pve, host, ws, name)
        finally:
            if running:
                with contextlib.suppress(RemoteError):  # a timer in the guest does it too
                    guest.quiesce('restore')
        try:
            attached = host.snap_attach(vmid, cfg.backup_reader.vmid, name)['attached']
            session.mount_snapshots(attached)
            yield {'snapshot': name, 'frozen': frozen, 'disks': attached}
        finally:
            with stop.finishing():
                with contextlib.suppress(RemoteError):  # stopping the reader unmounts whatever stays
                    session.unmount()
                reader_vmid = cfg.backup_reader.vmid
                if (pve.vm(reader_vmid) or {}).get('status') == 'running':
                    pve.shutdown(reader_vmid)  # the helper takes disks only from a stopped reader
                host.snap_detach(reader_vmid)
                if name in names(pve, vmid):
                    pve.delete_snapshot(vmid, name)
    finally:
        if not _locked(pve, vmid) and name not in names(pve, vmid):  # else the watcher finishes the work
            watching.done()

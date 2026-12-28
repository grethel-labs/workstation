#!/usr/bin/env python3
"""The guest's side of a restore (root; request on stdin).

    restore.py apply    copy the wanted items from the transfer disk beside their places, check them, give them to
                        the owners of the same names, then swap by renaming
    restore.py undo     swap the last restore back

What is on the disk is never overwritten or deleted: it is renamed to <name>.before-restore-<stamp>. The swap is
written down first (the journal), so an interrupted one is finished by the next call.
"""
from __future__ import annotations

import contextlib
import fcntl
import grp
import json
import os
import pwd
import shutil
import stat
import struct
import subprocess
import sys
import time

DISKS = ('home', 'workspace', 'library')
SERVICE_ACCOUNT = 'wsadmin'  # its home holds the service's own key; apply makes it, a restore never touches it
TRANSFER_SERIAL = 'ws-restore'
MOUNT = '/run/ws-restore'
JOURNAL = '/var/lib/workstation/restore/journal.json'
LOCK = '/run/ws-restore.lock'  # a copy goes on here even when its caller is gone
ACL_NAMES = ('system.posix_acl_access', 'system.posix_acl_default')


class RestoreError(RuntimeError):
    """Nothing was changed, unless the message says otherwise."""


def parts_of(item: str) -> list[str]:
    parts = item.split('/')
    if (len(parts) < 3 or parts[0] or parts[1] not in DISKS or any(p in ('', '.', '..') for p in parts[2:])
            or (parts[1] != 'workspace' and parts[2] == SERVICE_ACCOUNT)):
        raise RestoreError(f'not a path that can be restored: {item}')
    return parts[1:]


def _lexists(path: str) -> bool:
    return os.path.lexists(path)


def _plain_folders(base: str, parts: list[str], what: str) -> None:
    """Every folder above the item is a real folder or missing: a link could lead anywhere."""
    path = base
    for part in parts[:-1]:
        path = f'{path}/{part}'
        if _lexists(path) and not stat.S_ISDIR(os.lstat(path).st_mode):
            raise RestoreError(f'{what}: {path} is not a folder')


def _count(path: str) -> tuple[int, int]:
    """(regular files, their bytes), as restic counts them."""
    st = os.lstat(path)
    if stat.S_ISREG(st.st_mode):
        return 1, st.st_size
    files = size = 0
    if stat.S_ISDIR(st.st_mode):
        for root, _, names in os.walk(path):
            for name in names:
                st = os.lstat(os.path.join(root, name))
                if stat.S_ISREG(st.st_mode):
                    files, size = files + 1, size + st.st_size
    return files, size


def id_maps(then: dict, now: dict) -> tuple[dict, dict]:
    """{old id: new id} for users and groups that have the same name then and now."""
    return tuple({old: now[kind][name] for name, old in (then.get(kind) or {}).items()
                  if name in now[kind] and now[kind][name] != old} for kind in ('users', 'groups'))


def map_acl(value: bytes, users: dict, groups: dict) -> bytes:
    out = bytearray(value)
    for at in range(4, len(out) - 7, 8):
        tag, perm, number = struct.unpack_from('<HHI', out, at)
        table = users if tag == 2 else groups if tag == 8 else {}
        struct.pack_into('<HHI', out, at, tag, perm, table.get(number, number))
    return bytes(out)


def _current() -> dict:
    return {'users': {u.pw_name: u.pw_uid for u in pwd.getpwall() if u.pw_uid >= 1000},
            'groups': {g.gr_name: g.gr_gid for g in grp.getgrall() if g.gr_gid >= 1000}}


def _own(path: str, users: dict, groups: dict) -> None:
    if not users and not groups:
        return
    everything = [path]
    for root, dirs, names in os.walk(path):
        everything += [os.path.join(root, n) for n in (*dirs, *names)]
    seen = set()
    for one in everything:
        st = os.lstat(one)
        if (st.st_dev, st.st_ino) in seen:
            continue  # a second name of the same file: mapping it again would undo the first mapping
        seen.add((st.st_dev, st.st_ino))
        uid, gid = users.get(st.st_uid, st.st_uid), groups.get(st.st_gid, st.st_gid)
        if (uid, gid) != (st.st_uid, st.st_gid):
            os.lchown(one, uid, gid)
            if not stat.S_ISLNK(st.st_mode):
                os.chmod(one, stat.S_IMODE(st.st_mode))  # a change of owner clears set-id bits
        if stat.S_ISLNK(st.st_mode):
            continue
        for name in ACL_NAMES:
            try:
                value = os.getxattr(one, name, follow_symlinks=False)
            except OSError:
                continue
            os.setxattr(one, name, map_acl(value, users, groups), follow_symlinks=False)


def _copy(source: str, target: str) -> None:
    subprocess.run(['cp', '-a', '--sparse=always', '--', source, target], check=True)


def _write(journal: str, document: dict) -> None:
    os.makedirs(os.path.dirname(journal), mode=0o700, exist_ok=True)
    with open(f'{journal}.part', 'w') as f:
        json.dump(document, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f'{journal}.part', journal)


def _read(journal: str) -> dict:
    try:
        with open(journal) as f:
            return json.load(f)
    except OSError:
        return {}


class _Pins:
    """Folders held open. People of the workstation own what is in them and may move it or put a link in its place
    while root works there: a held folder stays the one that was checked, whatever happens to its path."""

    def __init__(self):
        self.held: dict[str, int] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for fd in self.held.values():
            os.close(fd)

    def folder(self, path: str) -> str:
        """A path to the folder through its handle; no link on the way is followed."""
        if path not in self.held:
            fd = os.open('/', os.O_PATH | os.O_DIRECTORY)
            try:
                for part in filter(None, path.split('/')):
                    step = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = step
            except FileNotFoundError:
                os.close(fd)
                raise
            except OSError:
                os.close(fd)
                raise RestoreError(f'{path}: something on the way is not a folder') from None
            self.held[path] = fd
        return f'/proc/{os.getpid()}/fd/{self.held[path]}'

    def private(self, path: str) -> str:
        """folder(), and it must be a copy folder that only this process's user can enter."""
        held = self.folder(path)
        st = os.stat(held)
        if st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise RestoreError(f'{path}: not the folder this restore made')
        return held


def _unused(path: str) -> str:
    """This name, or the next one nothing lies at."""
    n, name = 1, path
    while _lexists(name):
        n += 1
        name = f'{path}-{n}'
    return name


def finish(journal: str, rename=os.rename, held: _Pins | None = None, sign_out=None) -> bool:
    """Carry out what the journal still lists; True when there was something to do."""
    doc = _read(journal)
    if doc.get('state') != 'swapping':
        return False
    whole = [e['target'] for e in doc['entries'] if e['aside']]
    if whole:
        stopped = (sign_out or _sign_out)(whole)  # now, not before the copy: they would be back and writing by then
        doc['stopped'] = sorted({*doc.get('stopped', []), *(stopped or [])})
        _write(journal, doc)  # an interrupted swap still knows what to start again
    beside = []
    with contextlib.nullcontext(held) if held else _Pins() as pins:
        for e in doc['entries']:
            box, parent = os.path.dirname(e['staging']), os.path.dirname(e['target'])
            try:
                folder = pins.folder(parent)
                staged = f'{pins.private(box)}/{os.path.basename(e["staging"])}'
            except FileNotFoundError:
                continue  # done, or the folder was deleted since
            if not _lexists(staged):
                continue  # this one is done
            target = f'{folder}/{os.path.basename(e["target"])}'
            if not e['aside']:
                target = _unused(target)
                beside.append(f'{parent}/{os.path.basename(target)}')
            elif _lexists(target):
                aside = _unused(f'{folder}/{os.path.basename(e["aside"])}')
                rename(target, aside)
                beside.append(f'{parent}/{os.path.basename(aside)}')
            rename(staged, target)
        os.sync()
        _write(journal, {**doc, 'state': 'swapped'})
        for box in {os.path.dirname(e['staging']) for e in doc['entries']}:
            with contextlib.suppress(OSError, RestoreError):
                os.rmdir(f'{pins.folder(os.path.dirname(box))}/{os.path.basename(box)}')
        _measure(journal, pins, beside)
    _start(doc.get('stopped', []))
    return True


def _kept_file(journal: str) -> str:
    return f'{os.path.dirname(journal)}/kept.json'


def _size(path: str) -> int:
    """Bytes this takes on the disk."""
    total = os.lstat(path).st_blocks * 512
    if os.path.isdir(path) and not os.path.islink(path):
        for root, dirs, names in os.walk(path):
            total += sum(os.lstat(os.path.join(root, n)).st_blocks * 512 for n in (*dirs, *names))
    return total


def _measure(journal: str, pins: _Pins, paths: list[str]) -> None:
    """Note the size of the copies a restore keeps, once: walking them at every health check would be slow."""
    known = {e['path']: e['bytes'] for e in kept(journal)}
    for path in paths:
        with contextlib.suppress(OSError, RestoreError):
            held = f'{pins.folder(os.path.dirname(path))}/{os.path.basename(path)}'
            known[path] = _size(held)
    _write(_kept_file(journal), {'kept': [{'path': p, 'bytes': b} for p, b in known.items()]})


def kept(journal: str = JOURNAL) -> list[dict]:
    """The copies restores have left beside that are still there."""
    return [e for e in _read(_kept_file(journal)).get('kept', []) if _lexists(e['path'])]


def _free(path: str) -> int:
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path).free


def apply(request: dict, source: str, journal: str = JOURNAL, base: str = '', rename=os.rename, free=_free,
          accounts=_current, copy=_copy, sign_out=None) -> dict:
    finish(journal, sign_out=sign_out)
    items, stamp, beside = request['items'], request['stamp'], bool(request.get('beside'))
    entries, boxes, files, size, needed = [], {}, 0, 0, {}
    for item in items:
        parts = parts_of(item)
        _plain_folders(source, parts, 'the transfer disk')
        _plain_folders(base, parts, 'the workstation')
        wanted, target = f'{source}{item}', f'{base}{item}'
        if not _lexists(wanted):
            raise RestoreError(f'{item} is not on the transfer disk')
        parent = os.path.dirname(target)
        box = boxes.setdefault(parent, f'{parent}/.ws-restore-{stamp}-{len(boxes)}')
        entry = {'item': item, 'from': wanted, 'staging': f'{box}/{len(entries)}',
                 'target': f'{target}.restored-{stamp}' if beside else target,
                 'aside': '' if beside else f'{target}.before-restore-{stamp}'}
        if _lexists(entry['aside'] or entry['target']) or _lexists(box):
            raise RestoreError(f'{item}: a restore of this moment already lies there')
        n, b = _count(wanted)
        files, size = files + n, size + b
        needed[parts[0]] = needed.get(parts[0], 0) + b
        entries.append(entry)
    expect = request.get('expect')
    if expect and (files, size) != (expect['files'], expect['bytes']):
        raise RestoreError(f'the transfer disk holds {files} files with {size} bytes, the point holds '
                           f'{expect["files"]} with {expect["bytes"]}; nothing was changed')
    for disk, b in needed.items():
        if free(f'{base}/{disk}') < b:
            raise RestoreError(f'/{disk} has no room for {b} bytes beside what is there; nothing was changed')
    users, groups = id_maps(request.get('accounts') or {}, accounts())
    with _Pins() as pins:
        made = []
        try:
            for parent, box in boxes.items():
                if not os.path.isdir(parent):
                    _folders(pins, source, base, parent[len(base):], users, groups)
                inside = f'{pins.folder(parent)}/{os.path.basename(box)}'
                try:
                    os.mkdir(inside, 0o700)  # only root enters it: nobody changes the copy while it is made
                except FileExistsError:
                    raise RestoreError(f'{box[len(base):]} is in the way') from None
                held = pins.private(box)
                with contextlib.suppress(OSError):
                    os.removexattr(held, 'system.posix_acl_default')
                made.append((inside, held))
            for e in entries:
                staged = f'{pins.private(os.path.dirname(e["staging"]))}/{os.path.basename(e["staging"])}'
                copy(e['from'], staged)
                _own(staged, users, groups)
        except BaseException:
            for inside, held in made:
                _remove_copies(inside, held)
            raise
        os.sync()
        kept = [{k: e[k] for k in ('staging', 'target', 'aside')} for e in entries]
        _write(journal, {'state': 'swapping', 'stamp': stamp, 'beside': beside, 'entries': kept})
        finish(journal, rename, pins, sign_out)  # in the very folders that were checked
    shown = [e['target'][len(base):] for e in entries]
    return {'restored': list(items), 'beside': shown if beside else [],
            'replaced': [] if beside else [e['aside'][len(base):] for e in entries if _lexists(e['aside'])]}


def _folders(pins: _Pins, source: str, base: str, folder: str, users: dict, groups: dict) -> None:
    """The missing folders above an item, with owner and mode as in the point."""
    path = ''
    for part in folder.split('/')[1:]:
        above, path = path, f'{path}/{part}'
        if not os.path.isdir(f'{base}{path}'):
            st = os.lstat(f'{source}{path}')
            os.mkdir(f'{pins.folder(f"{base}{above}")}/{part}')
            made = pins.folder(f'{base}{path}')
            os.chown(made, users.get(st.st_uid, st.st_uid), groups.get(st.st_gid, st.st_gid))
            os.chmod(made, stat.S_IMODE(st.st_mode))


def _remove_copies(inside: str, held: str) -> None:
    """Only ever copies this run made itself, in its own folder (.ws-restore-*)."""
    for name in os.listdir(held):
        path = f'{held}/{name}'
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    with contextlib.suppress(OSError):
        os.rmdir(inside)


def undo(journal: str = JOURNAL, rename=os.rename, sign_out=None) -> dict:
    finish(journal, sign_out=sign_out)
    doc = _read(journal)
    if doc.get('state') != 'swapped' or doc.get('beside'):
        raise RestoreError('there is no restore to undo here (a restore beside today\'s version changes nothing)')
    stopped = (sign_out or _sign_out)([e['target'] for e in doc['entries']])
    back = []
    with _Pins() as pins:
        for n, e in enumerate(doc['entries']):
            try:
                folder = pins.folder(os.path.dirname(e['target']))
            except FileNotFoundError:
                continue
            target, aside = (f'{folder}/{os.path.basename(e[k])}' for k in ('target', 'aside'))
            middle = f'{folder}/.ws-restore-{doc["stamp"]}-undo-{n}'
            if _lexists(middle) and not _lexists(aside):
                rename(middle, aside)  # an undo that stopped half-way
            now, then = _lexists(target), _lexists(aside)
            if now and then:
                rename(target, middle)
                rename(aside, target)
                rename(middle, aside)
            elif then:
                rename(aside, target)
            elif now:
                rename(target, aside)
            back.append(e['target'])
        _measure(journal, pins, [f'{os.path.dirname(e["target"])}/{os.path.basename(e["aside"])}' for e in doc['entries']])
    os.sync()
    _start(stopped or [])
    return {'undone': back}


def _device() -> str:
    for _ in range(100):
        out = subprocess.run(['lsblk', '-dn', '-o', 'PATH,SERIAL'], capture_output=True, text=True, check=True).stdout
        for line in out.splitlines():
            if line.split()[1:] == [TRANSFER_SERIAL]:
                return line.split()[0]
        time.sleep(0.2)
    raise RestoreError('the transfer disk did not appear')


def _services(name: str, proc: str = '/proc') -> list[str]:
    """System services that have a process of this person."""
    uid, found = pwd.getpwnam(name).pw_uid, set()
    for pid in filter(str.isdigit, os.listdir(proc)):
        try:
            if os.stat(f'{proc}/{pid}').st_uid != uid:
                continue
            with open(f'{proc}/{pid}/cgroup') as f:
                group = f.read().strip()
        except OSError:
            continue
        if '/system.slice/' in group and group.endswith('.service'):
            found.add(group.rsplit('/', 1)[1])
    return sorted(found)


def _sign_out(paths: list[str]) -> list[str]:
    """End everything that runs as the people whose whole home is swapped, or it would go on writing into the old
    one. Returns their system services (a browser session is one), to be started again."""
    stopped = []
    for path in paths:
        parts = path.split('/')
        if len(parts) != 3 or parts[1] != 'home':
            continue
        name = parts[2]
        try:
            units = _services(name)
        except KeyError:
            continue  # no such account here: nothing runs as it
        for unit in units:
            # only units that are this person's own: never the login manager, which others need too
            user = subprocess.run(['systemctl', 'show', '-p', 'User', '--value', unit], capture_output=True, text=True)
            if user.stdout.strip() == name:
                subprocess.run(['systemctl', 'stop', unit], capture_output=True)
                stopped.append(unit)
        subprocess.run(['loginctl', 'terminate-user', name], capture_output=True)
        for _ in range(20):
            if subprocess.run(['pgrep', '-u', name], capture_output=True).returncode != 0:
                break
            time.sleep(0.5)
        subprocess.run(['pkill', '-KILL', '-u', name], capture_output=True)
    return stopped


def _start(units: list[str]) -> None:
    for unit in units:
        subprocess.run(['systemctl', 'start', '--no-block', unit], capture_output=True)


def main(argv: list[str]) -> int:
    request = json.load(sys.stdin)
    try:
        with open(LOCK, 'w') as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RestoreError('a restore is still running in the workstation; try again when it ended') from None
            out = _act(argv, request)
    except RestoreError as exc:
        print(json.dumps({'error': str(exc)}))
        return 1
    if out is None:
        return 2
    print(json.dumps(out))
    return 0


def _act(argv: list[str], request: dict) -> dict | None:
    if argv == ['undo']:
        return undo()
    if argv != ['apply']:
        return None
    device = _device()
    os.makedirs(MOUNT, mode=0o700, exist_ok=True)
    subprocess.run(['mount', '-o', 'ro,nosuid,nodev,noexec', device, MOUNT], check=True)
    try:
        return apply(request, f'{MOUNT}/ws')
    finally:
        subprocess.run(['umount', MOUNT], check=True)  # the service takes the disk away only when this works


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

"""Runs in the reader VM (root), before restic: writes the exclude list and point.json from the mounted snapshot.

The stock-take saw the files before the snapshot, so an exclusion counts only when the file in the snapshot still
has that size and time. Whatever is uncertain is backed up. The request comes on stdin; no secrets are in it."""
from __future__ import annotations

import hashlib
import json
import os
import random
import stat
import sys

SAMPLE = 20


def pattern(path: str) -> str | None:
    """A line of restic's exclude file that matches exactly this path, or None when there is none."""
    if '\n' in path:
        return None
    out = path.replace('\\', '\\\\').replace('*', '\\*').replace('?', '\\?').replace('[', '\\[').replace('$', '$$')
    if out[-1].isspace():  # restic trims its lines
        out = f'{out[:-1]}[{out[-1]}]'
    return out


def _unchanged(full: str, size: int, mtime_ns: int) -> bool:
    try:
        st = os.lstat(full)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == size and st.st_mtime_ns == mtime_ns


def _walk(root: str):
    """Everything below root that is no directory, without following links."""
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            yield entry.path, entry.stat(follow_symlinks=False)
                    except OSError:
                        continue  # restic reports what it cannot read
        except OSError:
            continue


def _sha256(path: str) -> str | None:
    digest = hashlib.sha256()
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
            while block := f.read(1 << 20):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def include(paths: list[str], meta: str = '/ws-meta') -> None:
    """The include file of a restore: exactly these paths, whatever their names."""
    lines = [pattern(p) for p in paths]
    if None in lines:
        raise ValueError('a name with a line break cannot be named')
    os.makedirs(meta, mode=0o700, exist_ok=True)
    with open(f'{meta}/include.txt', 'wb') as f:
        f.write(b''.join(os.fsencode(x) + b'\n' for x in lines))


def prepare(request: dict, ws: str = '/ws', meta: str = '/ws-meta') -> dict:
    disks = request['disks']
    lines, left_out, skip, back = [], [], set(), 0
    for path, size, mtime_ns, reason, *source in request['excluded']:
        full = ws + path
        inside = os.path.normpath(path) == path and any(path.startswith(f'/{d}/') for d in disks)
        line = pattern(full) if inside else None
        if line is None or not _unchanged(full, size, mtime_ns):
            back += 1
            continue
        lines.append(line)
        skip.add(full)
        left_out.append([path, size, reason, *source])

    owners, sample, files, total = {}, [], 0, 0
    for disk in disks:
        root = f'{ws}/{disk}'
        if disk in ('home', 'library'):
            with os.scandir(root) as entries:
                for e in entries:
                    if e.name != 'lost+found' and e.is_dir(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        owners[f'{disk}/{e.name}'] = [st.st_uid, st.st_gid]
        for path, st in _walk(root):
            if path in skip or not stat.S_ISREG(st.st_mode):  # restic counts regular files only
                continue
            files += 1
            total += st.st_size
            if len(sample) < SAMPLE:  # a reservoir: every file has the same chance
                sample.append(path)
            elif (at := random.randrange(files)) < SAMPLE:  # noqa: S311 (a sample, no secret)
                sample[at] = path

    facts = {'files': files, 'bytes': total}
    hashes = {p[len(ws) + 1:]: h for p in sorted(sample) if (h := _sha256(p))}
    os.makedirs(meta, mode=0o700, exist_ok=True)
    with open(f'{meta}/exclude.txt', 'wb') as f:
        f.write(b''.join(os.fsencode(x) + b'\n' for x in lines))
    with open(f'{meta}/left-out.json', 'w') as f:
        json.dump(left_out, f)
    with open(f'{meta}/point.json', 'w') as f:
        json.dump({**request['point'], **facts, 'owners': owners, 'sample': hashes}, f, indent=1)
    return {**facts, 'left_out': len(left_out), 'backed_up_after_all': back}


if __name__ == '__main__':
    asked = json.load(sys.stdin)
    print(json.dumps(include(asked['include']) if 'include' in asked else prepare(asked)))

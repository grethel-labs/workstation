#!/usr/bin/env python3
"""Fetches again what a point left out because it can be loaded again (design 5.5, step 6).

    reload.py collect   (root; request on stdin) one run per person with that person's own rights
    reload.py fetch     (the person; request on stdin) fetches the files

A file comes from a fixed host of its kind (sources.py), into a file beside its place, and only takes that
place when size and checksum are those the point says. Nothing that lies there is overwritten, no link is
followed below the person's folder. What cannot be fetched is named; that is no failure of the restore.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import json
import os
import pwd
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flatpaks  # noqa: E402
import podman  # noqa: E402
import sources  # noqa: E402
import stocktake  # noqa: E402

GONE = 'the source does not offer it any more'
UNREACHABLE = 'the source could not be reached'
DIFFERENT = 'the source now sends something else'
NO_ROOM = 'no room on the disk'
IN_THE_WAY = 'something else lies there'
REFUSED = 'not an allowed address or place'
BROKE = 'the run that fetches for this person failed'
WHY = (GONE, UNREACHABLE, DIFFERENT, NO_ROOM, IN_THE_WAY, REFUSED, BROKE, *flatpaks.WHY, *podman.WHY)
NAMED = 50
SECONDS = 24 * 3600
AT_ONCE = 6
SPARE = 256 * 1024 * 1024  # left free on the disk


class Unavailable(Exception):
    """Why a file could not be fetched: one of WHY."""


class Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, kind: str) -> None:
        self.kind = kind

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not sources.allowed(self.kind, newurl):
            raise Unavailable(REFUSED)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def web_get(kind: str, url: str):
    opener = urllib.request.build_opener(Redirects(kind))
    try:
        return opener.open(urllib.request.Request(url, headers={'User-Agent': 'workstation-restore'}), timeout=60)
    except urllib.error.HTTPError as exc:
        raise Unavailable(GONE if exc.code in (401, 403, 404, 410) else UNREACHABLE) from None


def _folder(root: str, parts: list[str]) -> int:
    """The folder root/parts opened step by step, following no link; missing folders are made."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    for part in parts:
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, dir_fd=fd)
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = below
    return fd


def _matches(fd: int, size: int, algo: str, checksum: str) -> bool:
    """Takes the open file over and closes it."""
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size != size:
            return False
        return hashlib.file_digest(f, algo).hexdigest() == checksum


def _download(folder: int, name: str, size: int, source: list, get) -> None:
    kind, url, algo, checksum = source
    # one name per target: what a killed run left half loaded goes now, and is never taken for the file
    part, digest, got = f'.ws-load-{hashlib.sha256(os.fsencode(name)).hexdigest()[:32]}', hashlib.new(algo), 0
    with contextlib.suppress(FileNotFoundError):
        os.unlink(part, dir_fd=folder)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=folder)
    try:
        with os.fdopen(fd, 'wb') as out, get(kind, url) as body:
            while got <= size and (block := body.read(min(1 << 20, size - got + 1))):
                got += len(block)
                digest.update(block)
                out.write(block)
        if got != size or digest.hexdigest() != checksum:
            raise Unavailable(DIFFERENT)
        os.link(part, name, src_dir_fd=folder, dst_dir_fd=folder)  # never over something that is there
    finally:
        os.unlink(part, dir_fd=folder)


def _one(roots: list[str], path: str, size: int, source: list, old: str | None, get) -> str:
    """'loaded' or 'there', or Unavailable."""
    root = next((r for r in roots if path.startswith(r + '/')), None)
    if root is None or os.path.normpath(path) != path or not sources.valid(source):
        raise Unavailable(REFUSED)
    _, _, algo, checksum = source
    *parts, name = path[len(root) + 1:].split('/')
    folder = _folder(root, parts)
    try:
        try:
            there = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        except FileNotFoundError:
            pass
        else:
            if _matches(there, size, algo, checksum):
                return 'there'
            raise Unavailable(IN_THE_WAY)
        if old:  # the folder the restore kept beside: the same file needs no download and no second room
            with contextlib.suppress(OSError):
                if _matches(os.open(old, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), size, algo, checksum):
                    os.link(old, name, dst_dir_fd=folder, follow_symlinks=False)
                    return 'loaded'
        room = os.fstatvfs(folder)
        if size + SPARE > room.f_bavail * room.f_frsize:
            raise Unavailable(NO_ROOM)
        _download(folder, name, size, source, get)
        return 'loaded'
    finally:
        os.close(folder)


def fetch(request: dict, get=web_get) -> dict:
    def one(item):
        path, size, source, old = item
        try:
            return path, size, _one(request['roots'], path, size, source, old, get)
        except Unavailable as exc:
            return path, size, str(exc)
        except http.client.HTTPException:  # a broken answer, which is no OSError
            return path, size, UNREACHABLE
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                return path, size, NO_ROOM
            return path, size, IN_THE_WAY if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EEXIST) else UNREACHABLE

    out = {'loaded': 0, 'bytes': 0, 'already_there': 0, 'failed': []}
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for path, size, what in pool.map(one, request['files']):
            if what == 'loaded':
                out['loaded'] += 1
                out['bytes'] += size
            elif what == 'there':
                out['already_there'] += 1
            else:
                out['failed'].append([path, what])
    if request.get('programs'):
        out['programs'] = flatpaks.reinstall(request['home'], request['programs'])
    if request.get('images'):
        out['images'] = podman.pull(request['images'], alone=bool(request.get('alone')))
    return out


def spawn(who: dict, request: dict) -> dict:
    return stocktake.spawn_as(who, request, [str(Path(__file__).resolve()), 'fetch'], SECONDS)


def _owner(who: dict, path: str) -> dict:
    """In a shared folder, whoever owns the folder the file lay in writes it; root's folders stay shared."""
    if who['name'] != stocktake.SHARED:
        return who
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    st = os.lstat(path)
    if st.st_uid == 0:
        return who
    try:
        account = pwd.getpwuid(st.st_uid)
    except KeyError:
        return {**who, 'uid': st.st_uid, 'name': f'uid {st.st_uid}'}
    return {'name': account.pw_name, 'uid': st.st_uid, 'gid': account.pw_gid, 'groups': [], 'login': True,
            'home': account.pw_dir}


def _programs_answer(answer: dict, wanted: list) -> dict:
    refs = {p[0] for p in wanted}
    names = [*answer['installed'], *answer['newer'], *[r for r, _ in answer['failed']]]
    if not set(names) <= refs or any(why not in WHY for _, why in answer['failed']):
        raise ValueError('unexpected answer')
    return {'installed': answer['installed'], 'there': int(answer['there']), 'newer': answer['newer'],
            'failed': answer['failed']}


@contextlib.contextmanager
def runtime_dir(uid: int, run=subprocess.run, base: str = '/run/user'):
    """Podman keeps its running state in the person's runtime directory, which is only there while they are signed
    in. Made for them when it is not; says whether it was, and takes it away unless they came meanwhile."""
    if os.path.isdir(f'{base}/{uid}'):
        yield False
        return
    run(['systemctl', 'start', f'user-runtime-dir@{uid}.service'], check=False)
    try:
        yield True
    finally:
        if run(['systemctl', 'is-active', '--quiet', f'user@{uid}.service'], check=False).returncode != 0:
            run(['systemctl', 'stop', f'user-runtime-dir@{uid}.service'], check=False)


def _images_answer(answer: dict, wanted: list) -> dict:
    names = {podman.label(*x[1:]) for x in wanted}
    if not {*answer['pulled'], *[n for n, _ in answer['failed']]} <= names or any(why not in WHY for _, why in answer['failed']):
        raise ValueError('unexpected answer')
    return {'pulled': answer['pulled'], 'there': int(answer['there']), 'failed': answer['failed']}


def collect(request: dict, spawn=spawn, base: str = '', runtime=runtime_dir) -> dict:
    people, _ = stocktake._people(base)
    failed, asked = [], {}
    programs = {'installed': [], 'there': 0, 'newer': [], 'failed': []}
    homes = {who['name']: (who, [r['path'] for r in roots], r2['path']) for who, roots in people
             for r2 in roots if r2['kind'] == 'home'}
    for name, wanted in request.get('programs', {}).items():
        if name not in homes or homes[name][0]['uid'] == 0:
            programs['failed'] += [[f'{name}: {p[0]}', REFUSED] for p in wanted]
            continue
        who, roots, home = homes[name]
        asked[(who['uid'], *roots)] = (who, roots, [], home, wanted, [])
    images = {'pulled': [], 'there': 0, 'failed': []}
    by_name = {who['name']: (who, [r['path'] for r in roots]) for who, roots in people}
    for name, wanted in request.get('images', {}).items():
        who, roots = by_name.get(name, (None, []))
        usable = bool(who) and who['uid'] != 0
        inside = [x for x in wanted if usable and os.path.normpath(x[0]) == x[0]
                  and any(x[0].startswith(r + '/') for r in roots)]
        images['failed'] += [[f'{name}: {podman.label(*x[1:])}', REFUSED] for x in wanted if x not in inside]
        if inside:
            asked.setdefault((who['uid'], *roots), (who, roots, [], None, [], []))[5].extend(inside)
    for item in request['files']:
        path = item[0]
        found = next(((who, [r['path'] for r in roots]) for who, roots in people
                      if any(path.startswith(r['path'] + '/') for r in roots)), None)
        who = found and _owner(found[0], path)
        if not who or who['uid'] == 0 or os.path.normpath(path) != path:
            failed.append([path, REFUSED])
            continue
        asked.setdefault((who['uid'], *found[1]), (who, found[1], [], None, [], []))[2].append(item)
    out = {'loaded': 0, 'bytes': 0, 'already_there': 0}
    for who, roots, files, home, wanted, pull in asked.values():
        try:
            with runtime(who['uid']) if pull else contextlib.nullcontext(False) as alone:
                answer = spawn(who, {'roots': roots, 'files': files,
                                     **({'home': home, 'programs': wanted} if wanted else {}),
                                     **({'images': pull} if pull else {}), **({'alone': True} if alone else {})})
            own = {item[0] for item in files}
            bad = [[p, why] for p, why in answer['failed'] if p in own and why in WHY]
            if len(bad) != len(answer['failed']):
                raise ValueError('unexpected answer')
            counts = {k: int(answer[k]) for k in out}
            done = _programs_answer(answer['programs'], wanted) if wanted else None
            pulled = _images_answer(answer['images'], pull) if pull else None
        except Exception:  # noqa: BLE001 - whatever one person's answer does, the others are reported
            failed += [[item[0], BROKE] for item in files]
            programs['failed'] += [[f'{who["name"]}: {p[0]}', BROKE] for p in wanted]
            images['failed'] += [[f'{who["name"]}: {podman.label(*x[1:])}', BROKE] for x in pull]
            continue
        if pulled:
            images['pulled'] += [f'{who["name"]}: {n}' for n in pulled['pulled']]
            images['failed'] += [[f'{who["name"]}: {n}', why] for n, why in pulled['failed']]
            images['there'] += pulled['there']
        if done:
            programs['installed'] += [f'{who["name"]}: {r}' for r in done['installed']]
            programs['newer'] += [f'{who["name"]}: {r}' for r in done['newer']]
            programs['failed'] += [[f'{who["name"]}: {r}', why] for r, why in done['failed']]
            programs['there'] += done['there']
        failed += bad
        out = {k: v + counts[k] for k, v in out.items()}
    return {**out, 'failed': {'count': len(failed), 'files': failed[:NAMED]},
            **({'programs': programs} if request.get('programs') else {}),
            **({'images': images} if request.get('images') else {})}


def main(argv: list[str]) -> int:
    request = json.load(sys.stdin)
    if argv == ['fetch']:
        json.dump(fetch(request), sys.stdout)
    elif argv == ['collect']:
        if stat.S_ISFIFO(os.fstat(1).st_mode) or stat.S_ISSOCK(os.fstat(1).st_mode):
            stocktake.watch_caller(1, stocktake.stop_run)
        print(json.dumps(collect(request)))
    else:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

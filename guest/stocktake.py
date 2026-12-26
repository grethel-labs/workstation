#!/usr/bin/env python3
"""What a backup of the data disks takes and leaves out (design 5.2). Reads only.

    stocktake.py collect   (root; request on stdin) runs one scan per person with that person's own rights,
                           checks the answers and puts them together
    stocktake.py scan      (the person; request on stdin) walks their folders and applies the rules

Rules, the first that matches: 1 saved games and backup.always: backed up; 2 backup.exclude: left out;
3 can be loaded again, with proof: left out; 4 caches by convention: left out, a file above 100 MB only with
proof; 5 everything else: backed up. Whatever is uncertain is backed up.

Files are read with the rights of their owner, never as root: they are the owner's to write, and whoever
writes them can at most misjudge their own data.
"""
from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import proofs  # noqa: E402
import saves  # noqa: E402

CACHE_PROOF_OVER = 100 * 1024 * 1024
LARGE = 5 * 1024 ** 3
MAX_FILES, MAX_DEPTH = 2_000_000, 64
MAX_ANSWER, WORKER_SECONDS = 256 * 1024 * 1024, 4 * 3600
REASONS = ('excluded', 'loadable', 'cache')
KINDS = ('huggingface', 'ollama', 'flatpak', 'image', 'minecraft', 'mod', 'steam')
TAG = b'Signature: 8a477f597d28d172789f06886806bc55'
CACHE_RE = re.compile(r'^(?:\.cache/|\.var/app/[^/]+/cache/)'
                      r'|(?:^|/)PrismLauncher/(?:instances/[^/]+/\.?minecraft/)?logs/'
                      r'|(?:^|/)steamapps/compatdata/[^/]+/pfx/drive_c/windows/')
GAME_RE = re.compile(r'(?:^|/)steamapps/common/([^/]+)/(.+)$')


def walk(root: str, files: dict, links: dict, tagged: set, counts: dict) -> None:
    """Regular files (size, mtime, ctime) and links below root, on its file system, following no link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def visit(fd: int, path: str, depth: int, device: int) -> None:
        with os.scandir(fd) as entries:
            for entry in entries:
                if len(files) + len(links) >= MAX_FILES:
                    counts['truncated'] = True
                    return
                name = f'{path}/{entry.name}'
                if depth == 0 and entry.name == 'lost+found':
                    continue  # root's own folder of a disk, not a person's data
                try:
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        files[name] = (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                        if entry.name == 'CACHEDIR.TAG':
                            with os.fdopen(os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd), 'rb') as f:
                                if f.read(len(TAG)) == TAG:
                                    tagged.add(path)
                    elif stat.S_ISLNK(st.st_mode):
                        links[name] = os.readlink(entry.name, dir_fd=fd)
                    elif stat.S_ISDIR(st.st_mode) and st.st_dev == device:
                        if depth >= MAX_DEPTH:
                            counts['truncated'] = True
                            continue
                        child = os.open(entry.name, flags, dir_fd=fd)
                        try:
                            visit(child, name, depth + 1, device)
                        finally:
                            os.close(child)
                except OSError:
                    counts['unreadable'] += 1

    try:
        fd = os.open(root, flags)
    except OSError:
        counts['unreadable'] += 1
        return
    try:
        visit(fd, root, 0, os.fstat(fd).st_dev)
    except OSError:
        counts['unreadable'] += 1
    finally:
        os.close(fd)


class Hashes:
    """Checksums, kept per file and computed again only when its size or times change."""

    def __init__(self, files: dict, kept: dict) -> None:
        self.files, self.kept, self.used = files, kept, {}

    def __call__(self, path: str, algo: str) -> str | None:
        stamp = list(self.files[path])
        entry = self.used.get(path)
        if entry is None:
            old = self.kept.get(path)
            entry = [*stamp, dict(old[3]) if old and old[:3] == stamp else {}]
            self.used[path] = entry
        if algo not in entry[3]:
            digest = hashlib.new(algo)
            try:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
                    while block := f.read(1 << 20):
                        digest.update(block)
                    st = os.fstat(f.fileno())
            except OSError:
                return None
            if [st.st_size, st.st_mtime_ns, st.st_ctime_ns] != stamp:
                return None  # changed while it was read
            entry[3][algo] = digest.hexdigest()
        return entry[3][algo]


def run_program(argv: list[str]) -> str | None:
    try:
        with tempfile.TemporaryDirectory() as cache:  # a program may write a cache: not into the person's folders
            done = subprocess.run(argv, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                                  env={**os.environ, 'XDG_CACHE_HOME': cache})
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return done.stdout[:1 << 20] if done.returncode == 0 else None


def _below(path: str, prefixes: list[str]) -> str | None:
    return next((x for x in prefixes if path == x or path.startswith(x + '/')), None)


def scan(request: dict, fetch=proofs.web_fetch, rules: saves.Saves | None = None, run=run_program) -> dict:
    rules = rules or saves.load()
    exclude, always = request.get('exclude') or [], request.get('always') or []
    counts = {'unreadable': 0, 'truncated': False}
    files: dict = {}
    links: dict = {}
    tagged: set = set()
    roots = request['roots']
    for root in roots:
        walk(root['path'], files, links, tagged, counts)
    hashes = Hashes(files, request.get('cache') or {})
    ctx = proofs.Context(files, links, fetch, run, request.get('mods') or [], hashes)
    claimed = proofs.claims(ctx, [r['path'] for r in roots if r['kind'] == 'home'])

    excluded, listed, named, folders = [], {}, {}, {}
    totals = {k: [0, 0] for k in ('backup', *REASONS)}

    def count(bucket: list, size: int) -> None:
        bucket[0] += size
        bucket[1] += 1

    for path, (size, mtime, _) in files.items():
        root = next(r for r in roots if path.startswith(r['path'] + '/'))
        rel = path[len(root['path']) + 1:]
        reason = None
        game = GAME_RE.search(rel)
        saved = (root['kind'] != 'shared' and rules.matches_home(rel)) or bool(game and rules.matches_game(*game.groups()))
        if saved or _below(path, always):
            pass
        elif chosen := _below(path, exclude):
            reason = 'excluded'
            count(named.setdefault(chosen, [0, 0]), size)
        else:
            claim = claimed.get(path)
            proof = claim and claim.expected()
            if proof and (claim.algo is None or hashes(path, claim.algo) == proof):
                reason = 'loadable'
                count(listed.setdefault((claim.kind, claim.name, claim.evidence), [0, 0]), size)
            elif claim is None and size <= CACHE_PROOF_OVER and (CACHE_RE.search(rel) or _tagged(path, root['path'], tagged)):
                reason = 'cache'
            else:
                folder = os.path.dirname(path)
                folders[folder] = folders.get(folder, 0) + size
        count(totals[reason or 'backup'], size)
        if reason:
            excluded.append([path, size, mtime, reason])

    return {'excluded': excluded, 'totals': totals, 'large': _large(folders, [r['path'] for r in roots]),
            'listed': [{'kind': k, 'name': n, 'evidence': e, 'bytes': b, 'files': f}
                       for (k, n, e), (b, f) in sorted(listed.items())],
            'named': [{'path': k, 'bytes': b, 'files': f} for k, (b, f) in sorted(named.items())],
            'cache': hashes.used, **counts}


def _tagged(path: str, root: str, tagged: set) -> bool:
    while len(path) > len(root):
        path = os.path.dirname(path)
        if path in tagged:
            return True
    return False


def _large(folders: dict, roots: list[str]) -> list[dict]:
    """The deepest folders that hold LARGE bytes or more of data that is backed up without being known."""
    total = dict(folders)
    for folder in sorted(folders, key=len, reverse=True):
        total.setdefault(folder, 0)
    for folder, size in folders.items():
        while folder not in roots:
            folder = os.path.dirname(folder)
            total[folder] = total.get(folder, 0) + size
    big = {f for f, size in total.items() if size >= LARGE}
    parents = {os.path.dirname(f) for f in big if f not in roots}
    return [{'path': f, 'bytes': total[f]} for f in sorted(big - parents)]


# --- root: one scan per person, answers checked ----------------------------------------------------

def _number(value) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('not a number')
    return value


def _text(value) -> str:
    if not isinstance(value, str) or len(value) > 300 or not value.isprintable():
        raise ValueError('not a name')
    return value


def check(result: dict, roots: list[str]) -> dict:
    """The answer of a scan, rebuilt from what is well formed; a path outside the person's own folders fails it."""
    def own(path, or_root=False) -> str:
        if not isinstance(path, str) or os.path.normpath(path) != path or not (
                any(path.startswith(r + '/') for r in roots) or (or_root and path in roots)):
            raise ValueError('a path outside the own folders')
        return path

    out = {'excluded': [[own(p), _number(s), _number(m), r] for p, s, m, r in result['excluded']
                        if r in REASONS or _fail()],
           'totals': {k: [_number(result['totals'][k][0]), _number(result['totals'][k][1])] for k in ('backup', *REASONS)},
           'large': [{'path': own(x['path'], True), 'bytes': _number(x['bytes'])} for x in result['large']],
           'listed': [{'kind': x['kind'] if x['kind'] in KINDS else _fail(), 'name': _text(x['name']),
                       'evidence': _text(x['evidence']), 'bytes': _number(x['bytes']), 'files': _number(x['files'])}
                      for x in result['listed']],
           # configured by the operator, so only its own words come back
           'named': [{'path': _text(x['path']), 'bytes': _number(x['bytes']), 'files': _number(x['files'])}
                     for x in result['named']],
           'unreadable': _number(result['unreadable']), 'truncated': result['truncated'] is True}
    cache = {}
    for path, (size, mtime, ctime, sums) in result['cache'].items():
        cache[own(path)] = [_number(size), _number(mtime), _number(ctime),
                            {a: h for a, h in sums.items() if a in ('sha1', 'sha256', 'sha512')
                             and re.fullmatch(r'[0-9a-f]{40,128}', h)}]
    out['cache'] = cache
    return out


def _fail():
    raise ValueError('unexpected value')


def watch_caller(fd: int, stop) -> None:
    """Call stop when nobody reads fd any more: the service was interrupted, so the scan ends too."""
    def wait() -> None:
        poller = select.poll()
        poller.register(fd, 0)  # errors are always reported: the other end of the pipe was closed
        while not any(event & (select.POLLERR | select.POLLHUP) for _, event in poller.poll()):
            pass
        stop()
    threading.Thread(target=wait, daemon=True).start()


_running: list[subprocess.Popen] = []


def stop_run() -> None:
    for worker in _running:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    os._exit(1)


def spawn_as(who: dict, request: dict) -> dict:
    """The scan in a process with that person's rights, behind everything else the desktop does."""
    groups = ['--init-groups'] if who.get('login') else [f'--groups={",".join(map(str, who["groups"]))}'
                                                        if who['groups'] else '--clear-groups']
    argv = ['setpriv', f'--reuid={who["uid"]}', f'--regid={who["gid"]}', *groups, 'env', '-i',
            f'HOME={who["home"]}', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8',
            'nice', '-n', '19', 'ionice', '-c', '3', sys.executable, '-I', '-B', str(Path(__file__).resolve()), 'scan']
    worker = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              start_new_session=True)
    _running.append(worker)
    try:
        out, err = worker.communicate(json.dumps(request), timeout=WORKER_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(worker.pid, signal.SIGKILL)
        raise
    finally:
        _running.remove(worker)
    if worker.returncode != 0 or len(out) > MAX_ANSWER:
        raise ValueError(f'the scan ended with {worker.returncode}: {err[-200:]}')
    return json.loads(out)


def _person(name: str, path: str) -> dict:
    st = os.lstat(path)
    try:
        login = pwd.getpwuid(st.st_uid).pw_name == name
    except KeyError:
        login = False
    return {'name': name, 'uid': st.st_uid, 'gid': st.st_gid, 'groups': [], 'login': login, 'home': path}


def _people(base: str) -> list[tuple[dict, list[dict]]]:
    """(who reads, which folders) for everything on the data disks."""
    found: dict[str, tuple[dict, list]] = {}
    for parent, kind in (('home', 'home'), ('library', 'library')):
        try:
            entries = sorted(os.scandir(f'{base}/{parent}'), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if e.is_dir(follow_symlinks=False) and e.name not in ('lost+found', 'shared'):
                person = found.setdefault(e.name, (_person(e.name, e.path), []))
                person[1].append({'path': e.path, 'kind': kind})
    shared = [x for x in (f'{base}/workspace', f'{base}/library/shared') if os.path.isdir(x) and not os.path.islink(x)]
    if shared:
        groups = sorted({os.stat(x).st_gid for x in shared} - {0})
        who = {'name': 'shared', 'uid': 65534, 'gid': 65534, 'groups': groups, 'login': False, 'home': '/nonexistent'}
        found[''] = (who, [{'path': x, 'kind': 'shared'} for x in shared])
    return list(found.values())


def collect(doc: dict, spawn=spawn_as, base: str = '', state: str = '/var/lib/workstation/stocktake') -> dict:
    people, excluded = {}, []
    os.makedirs(state, mode=0o700, exist_ok=True)
    for who, roots in _people(base):
        name, paths = who['name'], [r['path'] for r in roots]
        if who['uid'] == 0:
            people[name] = {'error': 'owned by root: not looked at, all of it is backed up'}
            continue
        kept = Path(state) / f'{name}.json'
        try:
            cache = json.loads(kept.read_text())
        except (OSError, ValueError):
            cache = {}
        request = {'roots': roots, 'cache': cache, 'exclude': doc.get('exclude') or [], 'always': doc.get('always') or [],
                   'mods': doc.get('mods') or []}
        try:
            result = check(spawn(who, request), paths)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
            people[name] = {'error': f'no usable answer, all of it is backed up: {exc}'[:300]}
            continue
        tmp = kept.with_suffix('.tmp')
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
            json.dump(result.pop('cache'), f)
        os.replace(tmp, kept)
        excluded += result.pop('excluded')
        people[name] = result
    return {'people': people, 'excluded': excluded}


def main(argv: list[str]) -> int:
    request = json.load(sys.stdin)
    if argv == ['scan']:
        json.dump(scan(request), sys.stdout)
    elif argv == ['collect']:
        if stat.S_ISFIFO(os.fstat(1).st_mode) or stat.S_ISSOCK(os.fstat(1).st_mode):
            watch_caller(1, stop_run)
        out = collect(request)
        del out['excluded']  # the list of single files is for the backup itself (design 5.3)
        print(json.dumps(out))
    else:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

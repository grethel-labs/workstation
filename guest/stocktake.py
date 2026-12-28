#!/usr/bin/env python3
"""What a backup of the data disks takes and leaves out (design 5.2). Reads only.

    stocktake.py collect   (root; request on stdin) runs one scan per person with that person's own rights,
                           checks the answers and puts them together
    stocktake.py scan      (the person; request on stdin) walks their folders and applies the rules

Rules, the first that matches: 1 saved games and backup.always: backed up; 2 backup.exclude: left out;
3 can be loaded again, with proof: left out; 4 caches by convention: left out, a file above 100 MB, one in a
model folder or with model weights only with proof; 5 everything else: backed up. Whatever is uncertain is backed up.

Files are read with the rights of their owner, never as root: they are the owner's to write, and whoever
writes them can at most misjudge their own data.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import pwd
import re
import select
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flatpaks
import podman  # noqa: E402
import proofs  # noqa: E402
import saves  # noqa: E402
import sources  # noqa: E402

CACHE_PROOF_OVER = 100 * 1024 * 1024
LARGE = 5 * 1024 ** 3
MAX_FILES, MAX_DEPTH = 2_000_000, 64
MAX_ANSWER, WORKER_SECONDS = 256 * 1024 * 1024, 4 * 3600
NAME_LENGTH, PATH_LENGTH = 300, 1000  # as config.py allows for chosen paths
SHARED = 'shared folders'  # not a user name: those have no space
REASONS = ('excluded', 'loadable', 'cache')
KINDS = ('huggingface', 'ollama', 'flatpak', 'image', 'minecraft', 'mod', 'steam')
TAG = b'Signature: 8a477f597d28d172789f06886806bc55'
CACHE_RE = re.compile(r'^(?:\.cache/|\.var/app/[^/]+/cache/)'
                      r'|(?:^|/)PrismLauncher/(?:instances/[^/]+/\.?minecraft/)?logs/'
                      r'|(?:^|/)steamapps/compatdata/[^/]+/pfx/drive_c/windows/')
# In a cache, these may be somebody's own work: a file there is left out only with proof (rule 3).
MODEL_RE = re.compile(r'(?:^|/)(?:(?:models|datasets|spaces)--[^/]+|models|hub/blobs|whisper|checkpoints)/'
                      r'|(?i:\.(?:gguf|safetensors|pt|pth|ckpt|onnx))$')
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


def tidy(name: str) -> str:
    """A public name as the report takes it: a game or mod may call itself anything."""
    return ''.join(c if c.isprintable() else '?' for c in name)[:NAME_LENGTH]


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
        reason = source = None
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
                url = claim.url()
                if url and sources.valid([claim.kind, url, claim.algo, proof]):
                    source = [claim.kind, url, claim.algo, proof]
                count(listed.setdefault((claim.kind, tidy(claim.name), claim.evidence), [0, 0]), size)
            elif (claim is None and size <= CACHE_PROOF_OVER and not MODEL_RE.search(rel)
                  and (CACHE_RE.search(rel) or _tagged(path, root['path'], tagged))):
                reason = 'cache'
            else:
                folder = os.path.dirname(path)
                folders[folder] = folders.get(folder, 0) + size
        count(totals[reason or 'backup'], size)
        if reason:
            excluded.append([path, size, mtime, reason, *([source] if source else [])])

    out_paths = {e[0] for e in excluded}
    notes = sorted({_note(reason, config in out_paths) for config, reason in ctx.unsafe.items()})
    return {'programs': ctx.programs, 'images': ctx.images, 'notes': notes, 'excluded': excluded, 'totals': totals, 'large': _large(folders, [r['path'] for r in roots]),
            'listed': [{'kind': k, 'name': n, 'evidence': e, 'bytes': b, 'files': f}
                       for (k, n, e), (b, f) in sorted(listed.items())],
            'named': [{'path': k, 'bytes': b, 'files': f} for k, (b, f) in sorted(named.items())],
            'cache': hashes.used, **counts}


def _note(reason: str, left_out: bool) -> str:
    what = 'so they are left out and the programs are only named' if left_out else 'and they are in the backup'
    return f'Flatpak: {reason}, {what}'


FLATPAK_NOTES = tuple(_note(r, x) for r in flatpaks.REASONS for x in (True, False))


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

class Unusable(ValueError):
    """Why an answer was not taken; the message is ours and holds nothing of the person's."""


def _number(value) -> int:
    if type(value) is not int or value < 0:
        raise Unusable('not a number')
    return value


def _text(value, length: int = NAME_LENGTH) -> str:
    if not isinstance(value, str) or len(value) > length or not value.isprintable():
        raise Unusable('not a name')
    return value


def check(result: dict, roots: list[str]) -> dict:
    """The answer of a scan, rebuilt from what is well formed; a path outside the person's own folders fails it."""
    def own(path, or_root=False) -> str:
        if not isinstance(path, str) or os.path.normpath(path) != path or not (
                any(path.startswith(r + '/') for r in roots) or (or_root and path in roots)):
            raise Unusable('a path outside the own folders')
        return path

    out = {'excluded': [[own(p), _number(s), _number(m), r, *_source(rest)] for p, s, m, r, *rest in result['excluded']
                        if r in REASONS or _fail()],
           'totals': {k: [_number(result['totals'][k][0]), _number(result['totals'][k][1])] for k in ('backup', *REASONS)},
           'large': [{'path': own(x['path'], True), 'bytes': _number(x['bytes'])} for x in result['large']],
           'listed': [{'kind': x['kind'] if x['kind'] in KINDS else _fail(), 'name': _text(x['name']),
                       'evidence': _text(x['evidence']), 'bytes': _number(x['bytes']), 'files': _number(x['files'])}
                      for x in result['listed']],
           # configured by the operator, so only its own words come back
           'named': [{'path': _text(x['path'], PATH_LENGTH), 'bytes': _number(x['bytes']), 'files': _number(x['files'])}
                     for x in result['named']],
           'unreadable': _number(result['unreadable']), 'truncated': result['truncated'] is True}
    out['programs'] = [_program(x) for x in result.get('programs', [])]
    out['images'] = [_image(x, own) for x in result.get('images', [])]
    out['notes'] = [x if x in FLATPAK_NOTES else _fail() for x in result.get('notes', [])]
    cache = {}
    for path, (size, mtime, ctime, sums) in result['cache'].items():
        cache[own(path)] = [_number(size), _number(mtime), _number(ctime),
                            {a: h for a, h in sums.items() if a in ('sha1', 'sha256', 'sha512')
                             and re.fullmatch(r'[0-9a-f]{40,128}', h)}]
    out['cache'] = cache
    return out


def _program(x: dict) -> dict:
    ref, remote, commit = _text(x['ref']), _text(x['remote']), _text(x['commit'])
    if not (flatpaks.APP_RE.fullmatch(ref) and flatpaks.REMOTE_RE.fullmatch(remote) and flatpaks.COMMIT_RE.fullmatch(commit)):
        _fail()
    return {'ref': ref, 'remote': remote, 'commit': commit}


def _image(x: dict, own) -> dict:
    store, name, tag, digest = own(x['store']), _text(x['name']), _text(x['tag']), _text(x['digest'])
    if not (podman.REPO_RE.fullmatch(name) and podman.DIGEST_RE.fullmatch(digest)
            and (not tag or podman.TAG_RE.fullmatch(tag))):
        _fail()
    return {'store': store, 'name': name, 'tag': tag, 'digest': digest,
            **({'also': [_text(n) for n in x['also']]} if x.get('also') else {})}


def _source(rest: list) -> list:
    if rest and not (len(rest) == 1 and sources.valid(rest[0])):
        _fail()
    return rest


def _fail():
    raise Unusable('unexpected value')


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


def spawn_as(who: dict, request: dict, run: list[str] | None = None, seconds: float = WORKER_SECONDS) -> dict:
    """The scan (or run: a script and its verb) with that person's rights, behind everything else the desktop does."""
    groups = ['--init-groups'] if who.get('login') else [f'--groups={",".join(map(str, who["groups"]))}'
                                                        if who['groups'] else '--clear-groups']
    argv = ['setpriv', f'--reuid={who["uid"]}', f'--regid={who["gid"]}', *groups, 'env', '-i',
            f'HOME={who["home"]}', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8',
            'nice', '-n', '19', 'ionice', '-c', '3', sys.executable, '-I', '-B',
            *(run or [str(Path(__file__).resolve()), 'scan'])]
    return answer_of(argv, json.dumps(request), seconds=seconds)


def answer_of(argv: list[str], request: str, limit: int = MAX_ANSWER, seconds: float = WORKER_SECONDS):
    """Run a scan and read its answer. The process belongs to the person, so it is not trusted to stop:
    more than limit bytes or longer than seconds ends it, and only the end of its error output is kept."""
    worker = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True)
    _running.append(worker)

    def send() -> None:
        try:
            worker.stdin.write(request.encode())
            worker.stdin.close()
        except OSError:
            pass

    out, err, deadline = bytearray(), bytearray(), time.monotonic() + seconds
    try:
        threading.Thread(target=send, daemon=True).start()
        with selectors.DefaultSelector() as ready:
            ready.register(worker.stdout, selectors.EVENT_READ, out)
            ready.register(worker.stderr, selectors.EVENT_READ, err)
            while ready.get_map():
                if time.monotonic() > deadline:
                    raise Unusable('the scan took too long')
                events = ready.select(timeout=1)
                if not events and worker.poll() is not None:
                    break  # ended, and only a child of it still holds a pipe
                for key, _ in events:
                    block = os.read(key.fileobj.fileno(), 1 << 16)
                    if not block:
                        ready.unregister(key.fileobj)
                        continue
                    key.data.extend(block)
                    if len(out) > limit:
                        raise Unusable('the answer is too long')
                    del err[:-4096]
        try:
            code = worker.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise Unusable('the scan took too long') from None
        if code != 0:
            raise Unusable(f'the scan ended with {code} {_kind(err)}'.rstrip())
        return json.loads(out)
    finally:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        worker.wait()
        worker.stdout.close()
        worker.stderr.close()
        _running.remove(worker)


def _kind(err: bytearray) -> str:
    """The name of the exception a traceback ends with, never its message (which may hold file names)."""
    lines = err.decode('utf-8', 'replace').strip().splitlines()
    found = re.match(r'(?:[a-z_]+\.)*([A-Z][A-Za-z]{0,40}(?:Error|Exception|Interrupt|Exit))(?::|$)', lines[-1] if lines else '')
    return f'({found.group(1)})' if found else ''


def _person(name: str, path: str) -> dict:
    st = os.lstat(path)
    try:
        login = pwd.getpwuid(st.st_uid).pw_name == name
    except KeyError:
        login = False
    return {'name': name, 'uid': st.st_uid, 'gid': st.st_gid, 'groups': [], 'login': login, 'home': path}


VOLUME_MARK = '.workstation-volume'

def _people(base: str) -> tuple[list[tuple[dict, list[dict]]], list[str]]:
    """(who reads, which folders) for everything on the data disks, and what is not looked at."""
    found: dict[str, tuple[dict, list]] = {}
    skipped = []
    for parent, kind in (('home', 'home'), ('library', 'library')):
        try:
            entries = sorted(os.scandir(f'{base}/{parent}'), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if e.name == 'lost+found' or (kind == 'library' and e.name == 'shared' and not e.is_symlink()):
                continue
            if e.name == VOLUME_MARK and e.is_file(follow_symlinks=False):
                continue  # our own file on every volume (provision.py)
            if e.is_dir(follow_symlinks=False):
                person = found.setdefault(e.name, (_person(e.name, e.path), []))
                person[1].append({'path': e.path, 'kind': kind})
            else:
                skipped.append(e.path)  # a link or a file beside the folders of people
    shared = []
    for path in (f'{base}/workspace', f'{base}/library/shared'):
        if os.path.islink(path):
            skipped.append(path)
        elif os.path.isdir(path):
            shared.append(path)
    out = list(found.values())
    if shared:
        groups = sorted({os.stat(x).st_gid for x in shared} - {0})
        who = {'name': SHARED, 'uid': 65534, 'gid': 65534, 'groups': groups, 'login': False, 'home': '/nonexistent'}
        out.append((who, [{'path': x, 'kind': 'shared'} for x in shared]))
    return out, skipped


def collect(doc: dict, spawn=spawn_as, base: str = '', state: str = '/var/lib/workstation/stocktake') -> dict:
    people, excluded, shared = {}, [], None
    os.makedirs(state, mode=0o700, exist_ok=True)
    everyone, skipped = _people(base)
    for who, roots in everyone:
        name, paths = who['name'], [r['path'] for r in roots]
        if who['uid'] == 0:
            report = {'error': 'owned by root: not looked at, all of it is backed up'}
        else:
            kept = Path(state) / f'{name}.json'
            try:
                cache = json.loads(kept.read_text())
            except (OSError, ValueError, RecursionError):
                cache = {}
            request = {'roots': roots, 'cache': cache, 'exclude': doc.get('exclude') or [],
                       'always': doc.get('always') or [], 'mods': doc.get('mods') or []}
            try:
                report = check(spawn(who, request), paths)
                tmp = kept.with_suffix('.tmp')
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
                    json.dump(report.pop('cache'), f)
                os.replace(tmp, kept)
                excluded += report.pop('excluded')
            except Exception as exc:  # noqa: BLE001 - whatever one person's answer does, the others are reported
                why = str(exc) if isinstance(exc, Unusable) else type(exc).__name__
                report = {'error': f'no usable answer, all of it is backed up: {why}'}
        if name == SHARED:
            shared = report
        else:
            people[name] = report
    accounts = {'users': {u.pw_name: u.pw_uid for u in pwd.getpwall() if u.pw_uid >= 1000},
                'groups': {g.gr_name: g.gr_gid for g in grp.getgrall() if g.gr_gid >= 1000}}  # a restore needs them
    return {'people': people, **({'shared': shared} if shared else {}), 'not_looked_at': skipped, 'excluded': excluded,
            'accounts': accounts}


def main(argv: list[str]) -> int:
    request = json.load(sys.stdin)
    if argv == ['scan']:
        json.dump(scan(request), sys.stdout)
    elif argv == ['collect']:
        if stat.S_ISFIFO(os.fstat(1).st_mode) or stat.S_ISSOCK(os.fstat(1).st_mode):
            watch_caller(1, stop_run)
        out = collect(request)
        if not request.get('full'):
            del out['excluded']  # the list of single files is for the backup itself (design 5.3)
        print(json.dumps(out))
    else:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

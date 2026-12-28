"""Runs in the reader VM after a restore test: checks what lies on the throwaway disk (design 5.6).

The files come from a workstation and may be hostile, so the caller runs this without root (see workstation/
verify.py), and nothing that needs the repository's password happens in the reader afterwards."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import urllib.parse

MAGIC = b'SQLite format 3\x00'
NAMED = 20
LIMIT = 3600  # seconds for one repository
LEVEL_LIMIT = 64 * 1024 * 1024


def _regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _sha256(path: str) -> str | None:
    if not _regular(path):
        return None
    digest = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            while block := f.read(1 << 20):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _sqlite(path: str) -> bool:
    try:
        db = sqlite3.connect(f'file:{urllib.parse.quote(path)}?mode=rw', uri=True)  # rw: a journal is replayed
        try:
            db.text_factory = bytes
            return db.execute('PRAGMA integrity_check(1)').fetchone()[0] == b'ok'
        finally:
            db.close()
    except sqlite3.OperationalError as exc:
        # a table that needs a function or collation of its program cannot be judged here
        return 'no such' in str(exc)
    except sqlite3.DatabaseError:
        return False


def _git(path: str) -> bool:
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': os.devnull}
    argv = ['git', '-c', 'safe.directory=*', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
            f'--git-dir={path}', 'fsck', '--full', '--no-dangling', '--no-progress']
    try:
        return subprocess.run(argv, env=env, capture_output=True, timeout=LIMIT, stdin=subprocess.DEVNULL).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def _level(path: str) -> bool:
    try:
        with gzip.open(path, 'rb') as f:
            data = f.read(LEVEL_LIMIT)
            return data[:1] == b'\x0a' and not f.read(1)  # a compound tag, readable to its end
    except (OSError, EOFError, ValueError):
        return False


def check(request: dict, ws: str = '/transfer/ws') -> dict:
    found: dict[str, dict] = {k: {'checked': 0, 'bad': []} for k in ('sample', 'sqlite', 'git', 'minecraft')}

    def note(kind: str, path: str, good: bool) -> None:
        found[kind]['checked'] += 1
        if not good and len(found[kind]['bad']) < NAMED:
            found[kind]['bad'].append(path[len(ws):].encode('utf-8', 'replace').decode())

    for rel, wanted in sorted(request['sample'].items()):  # before anything opens a database and replays its journal
        note('sample', f'{ws}/{rel}', _sha256(f'{ws}/{rel}') == wanted)
    for folder, dirs, files in os.walk(ws):
        dirs.sort()
        if 'HEAD' in files and 'objects' in dirs and 'refs' in dirs:
            note('git', folder, _git(folder))
        for name in sorted(files):
            path = f'{folder}/{name}'
            if not _regular(path):
                continue
            if name == 'level.dat':
                note('minecraft', path, _level(path))
            try:
                with open(path, 'rb') as f:
                    head = f.read(len(MAGIC))
            except OSError:
                continue
            if head == MAGIC:
                note('sqlite', path, _sqlite(path))
    return {'ok': not any(v['bad'] for v in found.values()), **found}


if __name__ == '__main__':
    print(json.dumps(check(json.load(sys.stdin))))

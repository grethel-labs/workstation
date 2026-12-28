"""Podman images of a person, left out of a backup because their public registry has them (proofs.images).

After a restore they are pulled again, as that person: by digest, without any sign-in, and get their tag back. An
image that is there already is left as it is. What is left of the store beside the images is not touched.

For a person who is not signed in, reload.py makes their runtime directory for this; `alone` says so."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile

NOT_HERE = 'podman is not installed in this workstation'
OTHER_STORE = 'podman now uses another image store for this person'
REFUSED = 'not an image of a public registry'
FAILED = 'podman could not pull it'
WHY = (NOT_HERE, OTHER_STORE, REFUSED, FAILED)

REPO_RE = re.compile(r'(?:docker\.io|ghcr\.io|quay\.io)(?:/[a-z0-9][a-z0-9._-]{0,127}){1,8}')
TAG_RE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,127}')
DIGEST_RE = re.compile(r'sha256:[0-9a-f]{64}')


def parse(reference: str) -> tuple[str, str] | None:
    """(repository, tag or '') of an image name of one of the three registries, else None."""
    repo, at, _ = reference.partition('@')
    tag = ''
    if ':' in repo.rsplit('/', 1)[-1]:
        repo, _, tag = repo.rpartition(':')
    elif not at:
        return None
    if not REPO_RE.fullmatch(repo) or (tag and not TAG_RE.fullmatch(tag)):
        return None
    return repo, tag


def label(name: str, tag: str, digest: str) -> str:
    return f'{name}:{tag}' if tag else f'{name}@{digest}'


def run_podman(argv: list[str]) -> tuple[int, str]:
    env = dict(os.environ)
    session = f'/run/user/{os.getuid()}'
    if os.path.isdir(session):  # where this person's own podman keeps its running state
        env['XDG_RUNTIME_DIR'] = session
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=3600, stdin=subprocess.DEVNULL, env=env,
                              cwd='/')  # the caller's folder is not the person's to read
    except FileNotFoundError:
        return 127, ''
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return 1, ''
    return done.returncode, done.stdout[:1 << 16]


def pull(images: list, run=run_podman, alone: bool = False) -> dict:
    """Pull [[store, repository, tag or '', digest]] with the rights of the person who calls."""
    out = {'pulled': [], 'there': 0, 'failed': []}
    code, root = run(['podman', 'info', '--format', '{{.Store.GraphRoot}}'])
    with tempfile.TemporaryDirectory() as tmp:
        nobody = f'{tmp}/auth.json'  # names no account: nothing this person is signed in to is used
        with open(nobody, 'w') as f:
            f.write('{}')
        for store, name, tag, digest in images:
            what = label(name, tag, digest)
            if not (REPO_RE.fullmatch(name) and DIGEST_RE.fullmatch(digest) and (not tag or TAG_RE.fullmatch(tag))):
                out['failed'].append([what, REFUSED])
            elif code != 0:
                out['failed'].append([what, NOT_HERE if code == 127 else FAILED])
            elif os.path.realpath(root.strip()) != os.path.realpath(store):
                out['failed'].append([what, OTHER_STORE])
            elif run(['podman', 'image', 'exists', what])[0] == 0:
                out['there'] += 1
            else:
                done, ident = run(['podman', 'pull', '-q', '--authfile', nobody, f'{name}@{digest}'])
                ident = ident.strip().rsplit('\n', 1)[-1]
                if done != 0 or not re.fullmatch(r'[0-9a-f]{64}', ident) \
                        or (tag and run(['podman', 'tag', ident, what])[0] != 0):
                    out['failed'].append([what, FAILED])
                else:
                    out['pulled'].append(what)
    if alone and code == 0:
        run(['podman', 'system', 'migrate'])  # ends the process podman leaves waiting; no container can be running
    return out

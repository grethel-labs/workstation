"""Runs in the reader VM: one restic call. The request (with the secrets) comes on stdin; secrets live in the
environment of restic and in files in memory (/run) only for the time of the call."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RESTIC = '/usr/local/bin/restic'


PUBLIC = ('RESTIC_REPOSITORY', 'RESTIC_CACHE_DIR', 'RCLONE_CONFIG', 'AWS_DEFAULT_REGION')


def secrets_of(request: dict) -> list[str]:
    """Every value of the request that must not show in an error text, longest first."""
    found = {v for k, v in request['env'].items() if k not in PUBLIC}
    for name, text in request['files'].items():
        if name in ('known_hosts', 'ca.pem'):  # public
            continue
        for line in text.splitlines():
            if name == 'rclone.conf':
                key, sep, value = line.partition('=')
                if not sep or key.strip() in ('type', 'url', 'vendor', 'user', 'provider', 'endpoint', 'region'):
                    continue
                line = value
                try:  # a token is a JSON object; its strings are secrets of their own
                    found.update(v for v in json.loads(value).values() if isinstance(v, str))
                except (ValueError, AttributeError):
                    pass
            if not line.startswith('-----'):
                found.add(line.strip())
    return sorted((v for v in found if len(v) >= 4), key=len, reverse=True)


def unreadable(stderr: str) -> list[str]:
    """The files restic said it could not read (its --json errors on stderr)."""
    found = []
    for line in stderr.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get('message_type') == 'error' and message.get('item'):
            found.append(str(message['item']))
    return found


def sums(listing: str) -> dict:
    """Regular files and their bytes in restic's --json listing."""
    files = size = 0
    for line in listing.splitlines():
        node = json.loads(line)
        if node.get('type') == 'file':
            files, size = files + 1, size + node.get('size', 0)
    return {'stdout': '', 'files': files, 'bytes': size}


def run(request: dict, base: str = '/run/ws-backup', call=subprocess.run) -> dict:
    os.makedirs(base, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as folder:
        for name, text in request['files'].items():
            if Path(name).name != name or name.startswith('.'):
                raise ValueError(f'not a file name: {name}')
            fd = os.open(os.path.join(folder, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                f.write(text if text.endswith('\n') else text + '\n')
        env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': folder,
               **{k: v.replace('{dir}', folder) for k, v in request['env'].items()}}
        argv = [RESTIC, *(a.replace('{dir}', folder) for a in request['args'])]
        p = call(argv, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    stderr = p.stderr
    for value in secrets_of(request):  # blanked first: cutting could leave half of one
        stderr = stderr.replace(value, '***')
    failed = unreadable(stderr)
    return {'code': p.returncode, 'stdout': p.stdout, 'stderr': stderr[-2000:], **(sums(p.stdout) if request.get('sum') else {}),
            **({'unreadable': failed[:20], 'unreadable_count': len(failed)} if failed else {})}


if __name__ == '__main__':
    print(json.dumps(run(json.load(sys.stdin))))

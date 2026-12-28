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
    return {'code': p.returncode, 'stdout': p.stdout, 'stderr': p.stderr[-2000:]}


if __name__ == '__main__':
    print(json.dumps(run(json.load(sys.stdin))))

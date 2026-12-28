"""The programs the reader VM gets: fixed releases, checked by SHA-256, loaded once by the caller."""
from __future__ import annotations

import bz2
import hashlib
import io
import os
import urllib.request
import zipfile
from pathlib import Path

from .ssh import RemoteError

PINS = {
    'restic': {'url': 'https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_linux_amd64.bz2',
               'sha256': '0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7', 'unpack': 'bz2'},
    'rclone': {'url': 'https://github.com/rclone/rclone/releases/download/v1.76.1/rclone-v1.76.1-linux-amd64.zip',
               'sha256': '76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31', 'unpack': 'zip'},
}
LIMIT = 200 * 1024 * 1024


def _open(url: str):
    return urllib.request.urlopen(url, timeout=120)  # noqa: S310 (fixed https addresses above)


def fetch(names: list[str], cache: Path, pins: dict = PINS, open_url=_open) -> dict[str, Path]:
    out = {}
    cache.mkdir(parents=True, exist_ok=True)
    for name in names:
        pin = pins[name]
        path = cache / f'{name}-{pin["sha256"][:16]}'
        if not path.exists():
            try:
                with open_url(pin['url']) as answer:
                    packed = answer.read(LIMIT)
            except OSError as exc:
                raise RemoteError(f'cannot load {name} from {pin["url"]}: {exc}') from None
            if hashlib.sha256(packed).hexdigest() != pin['sha256']:
                raise RemoteError(f'{name} from {pin["url"]} does not have the expected SHA-256; not used')
            if pin['unpack'] == 'bz2':
                data = bz2.decompress(packed)
            else:
                with zipfile.ZipFile(io.BytesIO(packed)) as z:
                    data = z.read(next(n for n in z.namelist() if n.endswith(f'/{name}')))
            part = path.with_suffix('.part')
            part.write_bytes(data)
            os.chmod(part, 0o755)
            os.replace(part, path)
        out[name] = path
    return out

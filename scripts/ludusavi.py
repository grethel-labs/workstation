#!/usr/bin/env python3
"""Make guest/data/ludusavi-paths.json.gz, the folders of saved games, from the Ludusavi manifest.

The manifest (MIT, https://github.com/mtkennerly/ludusavi-manifest) is 17 MB of YAML; only the paths
that exist on Linux are kept (Windows paths lie in Steam's compatdata, which is always backed up).
Needs PyYAML. To move the pin: set COMMIT and SHA256, run, and put the printed checksum in OUTPUT_SHA256.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

COMMIT = 'b5b1f86c079f1722b29aad37262266589baed35f'
SHA256 = '7e7dbfd8e51b6ccb60c7ce5f842d2b68cfdafce9e0657fa0a7e698d2d321b7ac'
URL = f'https://raw.githubusercontent.com/mtkennerly/ludusavi-manifest/{COMMIT}/data/manifest.yaml'
OUTPUT = Path(__file__).resolve().parents[1] / 'guest/data/ludusavi-paths.json.gz'
OUTPUT_SHA256 = 'd8ded882de9ecc9c79fd94b9380b63a499e8b3be2744546e18b418323531e763'
ANY = re.compile(r'<(storeUserId|storeGameId|osUserName)>')
ROOTS = {'<home>': '', '<xdgData>': '.local/share/', '<xdgConfig>': '.config/'}


def _clean(rest: str) -> str | None:
    rest = ANY.sub('*', rest.replace('\\', '/').strip('/'))
    parts = rest.split('/')
    if not rest or '<' in rest or any(p in ('', '.', '..') for p in parts):
        return None
    return rest


def condense(games: dict) -> dict:
    home: set[str] = set()
    by_dir: dict[str, set[str]] = {}
    for game in games.values():
        dirs = list(game.get('installDir') or {})
        for path, entry in (game.get('files') or {}).items():
            tags, when = entry.get('tags') or [], entry.get('when') or []
            if 'save' not in tags and 'config' not in tags:
                continue
            start, _, rest = path.partition('/')
            rest = _clean(rest)
            if rest is None:
                continue
            if start == '<base>':
                for name in dirs:
                    by_dir.setdefault(name, set()).add(rest)
            elif start in ROOTS:
                if when and all(w.get('os') in ('windows', 'mac') for w in when):
                    continue
                if not rest.split('/')[0].strip('*'):
                    continue  # "<xdgData>/*" would make everything a saved game
                home.add(ROOTS[start] + rest)
    return {'home': sorted(home), 'games': {k: sorted(v) for k, v in sorted(by_dir.items())}}


def pack(data: dict) -> bytes:
    doc = {'source': {'commit': COMMIT, 'sha256': SHA256}, **data}
    raw = json.dumps(doc, sort_keys=True, separators=(',', ':')).encode()
    return gzip.compress(raw, 9, mtime=0)


def main() -> int:
    import yaml
    with urllib.request.urlopen(URL, timeout=120) as resp:  # noqa: S310 (pinned https address)
        body = resp.read(64_000_000)
    if hashlib.sha256(body).hexdigest() != SHA256:
        print('the manifest does not have the pinned checksum', file=sys.stderr)
        return 1
    out = pack(condense(yaml.load(body, Loader=yaml.CSafeLoader)))
    OUTPUT.write_bytes(out)
    print(f'{OUTPUT}: {len(out)} bytes, sha256 {hashlib.sha256(out).hexdigest()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

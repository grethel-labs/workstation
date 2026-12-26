"""Which paths are saved games: the Ludusavi list and the folders this service adds. Pure.

Patterns are matched by this file's own translation ('*' within one folder, everything else is plain
text), never by a shell. A match covers everything below it.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parent / 'data/ludusavi-paths.json.gz'
PRISM = [f'{base}/instances/*/{mc}/{folder}'
         for base in ('.var/app/org.prismlauncher.PrismLauncher/data/PrismLauncher', '.local/share/PrismLauncher')
         for mc in ('minecraft', '.minecraft')
         for folder in ('saves', 'screenshots', 'XaeroWaypoints', 'XaeroWorldMap', 'journeymap')]
# anywhere below a person's folder: Steam's data of Windows games (but not Proton's Windows files) and userdata
STEAM = re.compile(r'(?:^|/)(?:steamapps/compatdata/(?![^/]+/pfx/drive_c/windows(?:/|$))[^/]+|Steam/userdata)(?:/|$)')


def _compile(patterns: list[str]) -> re.Pattern | None:
    if not patterns:
        return None
    parts = ('[^/]*'.join(re.escape(piece) for piece in pattern.split('*')) for pattern in patterns)
    return re.compile(f'(?:{"|".join(parts)})(?:/|$)')


class Saves:
    def __init__(self, home: list[str], games: dict[str, list[str]]) -> None:
        # by first segment, so that a path is only tried against patterns that can fit
        first: dict[str, list[str]] = {}
        for pattern in [*home, *PRISM]:
            first.setdefault(pattern.split('/')[0], []).append(pattern)
        self._any = _compile([p for key, group in first.items() if '*' in key for p in group])
        self._home = {key: _compile(group) for key, group in first.items() if '*' not in key}
        self._patterns, self._games = games, {}

    def matches_home(self, rel: str) -> bool:
        """rel: below a person's home (or their folder of the library)."""
        found = self._home.get(rel.split('/', 1)[0])
        return bool((found and found.match(rel)) or (self._any and self._any.match(rel)) or STEAM.search(rel))

    def matches_game(self, install_dir: str, rel: str) -> bool:
        """rel: below the folder of an installed game."""
        if install_dir not in self._games:
            self._games[install_dir] = _compile(self._patterns.get(install_dir, []))
        return bool(self._games[install_dir] and self._games[install_dir].match(rel))


def load(path: Path = DATA) -> Saves:
    data = json.loads(gzip.decompress(path.read_bytes()))
    return Saves(data['home'], data['games'])

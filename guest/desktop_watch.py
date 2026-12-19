#!/usr/bin/env python3
"""The latest browser login takes the console (the workstation service installs this as a unit).

Each holder's browser session logs its page loads to ~/.vnc/*.log. A signed-in page load of a holder's
session means that person opened their desktop: provision.browser_login gives them the console.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision  # noqa: E402

USERS = '/etc/workstation/console-users'
POLL = 1.0


def holders() -> list[str]:
    path = Path(USERS)
    return path.read_text().split() if path.exists() else []


def scan(offsets: dict[Path, int]) -> list[str]:
    """New log lines since the last scan -> the people whose page load they show."""
    found = []
    for name in holders():
        for log in sorted(Path(f'/home/{name}/.vnc').glob('*.log')):
            try:
                size = log.stat().st_size
            except OSError:
                continue
            if log not in offsets or size < offsets[log]:
                offsets[log] = size if log not in offsets else 0
            if size == offsets[log]:
                continue
            with open(log, 'rb') as f:
                f.seek(offsets[log])
                data = f.read(size - offsets[log])
            offsets[log] = size
            if any(provision.is_browser_login(ln) for ln in data.decode('utf-8', 'replace').splitlines()):
                found.append(name)
    return found


def main() -> int:
    offsets: dict[Path, int] = {}
    scan(offsets)  # start at the end: old logins are no news
    while True:
        time.sleep(POLL)
        for name in dict.fromkeys(scan(offsets)):
            provision.browser_login(name)


if __name__ == '__main__':
    sys.exit(main())

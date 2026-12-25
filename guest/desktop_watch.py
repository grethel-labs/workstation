#!/usr/bin/env python3
"""The latest browser login takes the console (the workstation service installs this as a unit).

Each browser session logs its page loads to ~/.vnc/*.log. A signed-in page load of a holder's session means
that person opened their desktop: provision.browser_login gives them the console (one_desktop). With
browser.phone: format the same log carries the phone's wishes (phone_watch.py).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phone_format  # noqa: E402
import phone_watch  # noqa: E402
import provision  # noqa: E402

USERS = '/etc/workstation/console-users'
TAKEOVER = '/etc/workstation/browser-takes-console'  # one_desktop
OFFSETS = '/run/workstation-watch-offsets.json'  # how far each web log was read
POLL = 1.0


def holders() -> list[str]:
    path = Path(USERS)
    return path.read_text().split() if path.exists() else []


def browser_users() -> list[str]:
    return sorted(env.stem for env in Path('/etc/workstation/kasm').glob('*.env'))


def scan(offsets: dict[Path, int], names: list[str]) -> list[tuple[str, str]]:
    """(person, new log line) of these people since the last scan."""
    found = []
    for name in names:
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
            found += [(name, line) for line in data.decode('utf-8', 'replace').splitlines()]
    return found


def load_offsets() -> dict[Path, int]:
    try:
        return {Path(k): int(v) for k, v in json.loads(Path(OFFSETS).read_text()).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def save_offsets(offsets: dict[Path, int]) -> None:
    Path(OFFSETS).write_text(json.dumps({str(k): v for k, v in offsets.items()}))


def wishes(lines: list[tuple[str, str]]) -> list[tuple[str, object]]:
    return [(n, v) for n, line in lines if (v := phone_format.parse_request(line)) is not None]


def start(phones, names: list[str]) -> dict[Path, int]:
    """Where to read the logs from. Old logins are no news; but what phones and computers asked for since the
    last read (the watcher died or was restarted) still counts: a computer must not stay in the phone's format."""
    offsets = load_offsets() if phones else {}
    known = bool(offsets)
    missed = scan(offsets, names)  # without saved places: from the end
    if phones:
        if known:
            phones.tick(names, wishes(missed))
        save_offsets(offsets)
    return offsets


def logins(lines: list[tuple[str, str]], takers: list[str]) -> list[str]:
    """Who of the console holders opened their desktop."""
    return list(dict.fromkeys(n for n, line in lines if n in takers and provision.is_browser_login(line)))


def main() -> int:
    phones = phone_watch.Watcher() if Path(phone_watch.ENABLED).exists() else None
    take = Path(TAKEOVER).exists()

    def everyone() -> list[str]:
        return browser_users() if phones else holders()

    offsets = start(phones, everyone())
    while True:
        time.sleep(POLL)
        names = everyone()
        before = dict(offsets)
        lines = scan(offsets, names)
        for name in logins(lines, holders() if take else []):
            provision.browser_login(name)
        if phones:
            phones.tick(names, wishes(lines))
            if offsets != before:
                save_offsets(offsets)


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Log the GPU console in again after a logout (the workstation service installs this as a timer).

lightdm logs the autologin user in once per start. After a logout it stays on the greeter, Sunshine
dies with the session and Moonlight cannot connect. This runs every few seconds; when lightdm has been
up for a while and the console holder has no session on the seat twice in a row, lightdm is restarted.
"""
from __future__ import annotations

import fcntl
import re
import subprocess
import sys
from pathlib import Path

LIGHTDM_CONF = '/etc/lightdm/lightdm.conf.d/50-workstation.conf'
STATE = '/run/workstation-console-watch'
LOCK = '/run/workstation-console.lock'  # held while the console changes hands
SETTLE_SECONDS = 45  # lightdm is still logging the person in before this
LOOKS = 2  # misses in a row before a restart


def decide(has_session: bool, lightdm_active: bool, lightdm_age: float, misses: int,
           locked: bool = False) -> tuple[bool, int]:
    """(restart lightdm now, misses to remember). A switch in progress is no outage."""
    if locked:
        return False, misses
    if has_session or not lightdm_active or lightdm_age < SETTLE_SECONDS:
        return False, 0
    misses += 1
    if misses >= LOOKS:
        return True, 0
    return False, misses


def has_session(sessions: str, holder: str, state_of) -> bool:
    """loginctl list-sessions output: a session of HOLDER on the seat that is not "closing" (a logged-out
    session stays listed so while a leftover program runs)."""
    return any(len(c) >= 4 and c[2:4] == [holder, 'seat0'] and state_of(c[0]) != 'closing'
               for c in (ln.split() for ln in sessions.splitlines()))


def _out(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=False).stdout


def main() -> int:
    conf = Path(LIGHTDM_CONF)
    m = re.search(r'^autologin-user=(\S+)$', conf.read_text(), re.M) if conf.exists() else None
    if not m:
        return 0
    holder = m.group(1)
    active = _out(['systemctl', 'is-active', 'lightdm.service']).strip() == 'active'
    stamp = _out(['systemctl', 'show', 'lightdm.service', '-p', 'ActiveEnterTimestampMonotonic', '--value']).strip()
    uptime = float(Path('/proc/uptime').read_text().split()[0])
    age = uptime - int(stamp) / 1e6 if stamp.isdigit() and int(stamp) > 0 else 0.0
    has = has_session(_out(['loginctl', 'list-sessions', '--no-legend']), holder,
                      lambda sid: _out(['loginctl', 'show-session', sid, '-p', 'State', '--value']).strip())
    state = Path(STATE)
    misses = int(state.read_text() or 0) if state.exists() else 0
    with open(LOCK, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = False
        except OSError:
            locked = True
        restart, misses = decide(has, active, age, misses, locked)
        state.write_text(str(misses))
        if restart:
            print(f'console of {holder} has no session: restarting lightdm', flush=True)
            subprocess.run(['systemctl', 'restart', 'lightdm.service'], check=False)
    return 0


if __name__ == '__main__':
    sys.exit(main())

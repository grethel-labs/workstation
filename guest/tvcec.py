#!/usr/bin/env python3
"""HDMI-CEC for the TV session through a USB-CEC adapter passed to the VM (libcec's cec-client).

At start it wakes the TV and makes this machine the active source; then it turns the TV
remote's keys (as libcec reports them) into key presses in the session. Without an
adapter cec-client finds nothing and this exits quietly.
"""
from __future__ import annotations

import re
import subprocess
import sys

KEYS = {'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right', 'select': 'Return', 'exit': 'Escape',
        'back': 'Escape', 'root menu': 'XF86HomePage', 'play': 'XF86AudioPlay', 'pause': 'XF86AudioPause',
        'stop': 'XF86AudioStop', 'fast forward': 'XF86AudioForward', 'rewind': 'XF86AudioRewind',
        'channel up': 'Prior', 'channel down': 'Next'}
PRESSED = re.compile(r'key pressed: ([a-z ]+?) \(')


def key_for(line: str) -> str | None:
    m = PRESSED.search(line)
    return KEYS.get(m.group(1)) if m else None


def main() -> int:
    probe = subprocess.run(['cec-client', '-l'], capture_output=True, text=True)
    if 'Found devices: NONE' in probe.stdout or probe.returncode != 0:
        return 0
    subprocess.run(['cec-client', '-s', '-d', '1', '-o', 'Workstation'], input='on 0\nas\n', capture_output=True,
                   text=True, timeout=30)
    proc = subprocess.Popen(['cec-client', '-t', 'p', '-d', '8', '-o', 'Workstation'], stdout=subprocess.PIPE, text=True)
    for line in proc.stdout:
        key = key_for(line)
        if key:
            subprocess.run(['xdotool', 'key', key], capture_output=True)
    return proc.wait()


if __name__ == '__main__':
    sys.exit(main())

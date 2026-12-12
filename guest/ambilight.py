#!/usr/bin/env python3
"""Screen-edge light for the TV: HyperHDR captures the console and sends DDP to WLED.

    ambilight.py configure     (as the TV user, in the TV session) set HyperHDR up from
                               /etc/workstation/ambilight.json: capture, DDP target, LED layout

The LED layout is a list of edges in strip order ({side, count, direction}); two bottom
edges are the left and right half of the bottom with a gap in the middle (the owner's
TV strip). HyperHDR's own admin password is replaced by a random one on first use and
kept in ~/.config/workstation/hyperhdr-admin (0600).
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import time
from pathlib import Path

SETTINGS = Path(os.environ.get('AMBILIGHT_CONFIG', '/etc/workstation/ambilight.json'))
PORT = 19444  # HyperHDR's JSON server; its login holds for the connection (the HTTP JSON-RPC has no login)
DEPTH = 0.08  # how far into the picture an LED looks


def _positions(count: int, low: float, high: float, reverse: bool) -> list[tuple[float, float]]:
    step = (high - low) / count
    spans = [(low + i * step, low + (i + 1) * step) for i in range(count)]
    return list(reversed(spans)) if reverse else spans


def leds(edges: list[dict], bottom_gap: float) -> list[dict]:
    """HyperHDR `leds` (strip order) for the edges."""
    out = []
    bottoms = [i for i, e in enumerate(edges) if e['side'] == 'bottom']
    half = (1 - bottom_gap) / 2
    for i, e in enumerate(edges):
        side, n, d = e['side'], e['count'], e['direction']
        if side in ('top', 'bottom'):
            low, high = 0.0, 1.0
            if side == 'bottom' and len(bottoms) == 2:
                low, high = (0.0, half) if i == bottoms[0] else (1 - half, 1.0)
            spans = _positions(n, low, high, d == 'right_to_left')
            v = (0.0, DEPTH) if side == 'top' else (1 - DEPTH, 1.0)
            out += [{'hmin': round(a, 4), 'hmax': round(b, 4), 'vmin': v[0], 'vmax': round(v[1], 4)} for a, b in spans]
        else:
            spans = _positions(n, 0.0, 1.0, d == 'bottom_to_top')
            h = (0.0, DEPTH) if side == 'left' else (1 - DEPTH, 1.0)
            out += [{'hmin': h[0], 'hmax': round(h[1], 4), 'vmin': round(a, 4), 'vmax': round(b, 4)} for a, b in spans]
    return out


def hyperhdr_config(s: dict) -> dict:
    return {
        'systemControl': {'systemInstanceEnable': True},
        'systemGrabber': {'device': 'X11: Display nr: 0', 'videoMode': 512, 'fps': 30, 'hdrToneMapping': False},
        'device': {'type': 'ddp', 'host': s['wled'], 'port': s['port'], 'colorOrder': 'rgb', 'refreshTime': 0},
        'smoothing': {'enable': True, 'type': 'HybridRgbInterpolator', 'time_ms': 25, 'updateFrequency': 60},
        'blackborderdetector': {'enable': True, 'threshold': 5, 'mode': 'default'},
        'leds': leds(s['edges'], s['bottom_gap']),
    }


class Session:
    """One connection to HyperHDR's JSON server: one JSON request and one reply per line."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=10)
        self.file = self.sock.makefile('rwb')
        self.tan = 0

    def call(self, body: dict) -> dict:
        self.tan += 1
        self.file.write((json.dumps({**body, 'tan': self.tan}) + '\n').encode())
        self.file.flush()
        line = self.file.readline()
        if not line:
            raise OSError('HyperHDR closed the connection')
        return json.loads(line)

    def close(self) -> None:
        self.file.close()
        self.sock.close()


def connect() -> Session:
    for _ in range(60):
        try:
            return Session(PORT)
        except OSError:
            time.sleep(2)
    return Session(PORT)


def configure() -> int:
    s = json.loads(SETTINGS.read_text())
    keep = Path.home() / '.config/workstation/hyperhdr-admin'
    password = keep.read_text().strip() if keep.exists() else 'hyperhdr'  # HyperHDR's documented default
    session = connect()
    try:
        if not session.call({'command': 'authorize', 'subcommand': 'login', 'password': password}).get('success'):
            print(json.dumps({'configured': False, 'error': 'HyperHDR refused the admin password'}))
            return 1
        if not keep.exists():
            new = secrets.token_urlsafe(24)
            r = session.call({'command': 'authorize', 'subcommand': 'newPassword', 'password': password, 'newPassword': new})
            if r.get('success'):
                keep.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, 'w') as f:
                    f.write(new + '\n')
        config = hyperhdr_config(s)
        result = session.call({'command': 'config', 'subcommand': 'setconfig', 'config': config})
    finally:
        session.close()
    print(json.dumps({'configured': bool(result.get('success')), 'leds': len(config['leds']),
                      **({'error': result.get('error')} if not result.get('success') else {})}))
    return 0 if result.get('success') else 1


if __name__ == '__main__':
    sys.exit(configure() if sys.argv[1:] == ['configure'] else 2)

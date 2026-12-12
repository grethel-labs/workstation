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
import sys
import time
import urllib.request
from pathlib import Path

SETTINGS = Path(os.environ.get('AMBILIGHT_CONFIG', '/etc/workstation/ambilight.json'))
API = 'http://127.0.0.1:8090/json-rpc'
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


def call(body: dict, token: str | None = None) -> dict:
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json',
                                          **({'Authorization': f'token {token}'} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 (local HyperHDR)
        return json.loads(resp.read() or b'{}')


def configure() -> int:
    s = json.loads(SETTINGS.read_text())
    for _ in range(60):
        try:
            call({'command': 'serverinfo'})
            break
        except OSError:
            time.sleep(2)
    keep = Path.home() / '.config/workstation/hyperhdr-admin'
    password = keep.read_text().strip() if keep.exists() else 'hyperhdr'  # HyperHDR's documented default
    login = call({'command': 'authorize', 'subcommand': 'login', 'password': password})
    token = login.get('info', {}).get('token') if isinstance(login.get('info'), dict) else login.get('token')
    if not keep.exists():
        new = secrets.token_urlsafe(24)
        r = call({'command': 'authorize', 'subcommand': 'newPassword', 'password': password, 'newPassword': new}, token)
        if r.get('success'):
            keep.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                f.write(new + '\n')
    result = call({'command': 'config', 'subcommand': 'setconfig', 'config': hyperhdr_config(s)}, token)
    print(json.dumps({'configured': bool(result.get('success')), 'leds': len(hyperhdr_config(s)['leds'])}))
    return 0 if result.get('success') else 1


if __name__ == '__main__':
    sys.exit(configure() if sys.argv[1:] == ['configure'] else 2)

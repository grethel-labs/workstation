#!/usr/bin/env python3
"""tv-home: the TV's launcher. Runs as the TV user inside the TV session.

    tvhome.py serve      HTTP on 127.0.0.1:8765: the launcher page, its state, launching apps
    tvhome.py browser    show the launcher full screen (Firefox kiosk), again whenever it closes
    tvhome.py home       close the app in front and show the launcher (bound to the remote's Home key)

Apps are a fixed table; the configuration only chooses which of them appear. Requests
that change something need the header X-TV-Home (a page of another origin cannot send
it without a CORS preflight, which this server never allows).
"""
from __future__ import annotations

import json
import re
import os
import signal
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 8765
CONFIG = Path(os.environ.get('TVHOME_CONFIG', '/etc/workstation/tv.json'))
MOOD = Path(os.environ.get('TVHOME_MOOD', '/etc/workstation/mood.json'))
FIREFOX = ['flatpak', 'run', 'org.mozilla.firefox']
PROFILES = Path.home() / '.var/app/org.mozilla.firefox/tv-profiles'
# YouTube serves its 10-foot interface (youtube.com/tv) only to TV devices; this is the
# user agent of a smart TV browser. It changes nothing about DRM or quality limits.
TV_UA = ('Mozilla/5.0 (SMART-TV; Linux; Tizen 6.5) AppleWebKit/537.36 (KHTML, like Gecko) '
         '85.0.4183.93/6.5 TV Safari/537.36')

APPS = {
    'jellyfin': {'label': 'Jellyfin', 'note': 'Filme & Serien',
                 'argv': ['flatpak', 'run', 'org.jellyfin.JellyfinDesktop', '--tv', '--fullscreen', '--scale-factor', '{scale}']},
    'youtube': {'label': 'YouTube', 'note': 'bis 4K', 'web': 'https://www.youtube.com/tv', 'ua': TV_UA},
    'netflix': {'label': 'Netflix', 'note': '720p (Linux)', 'web': 'https://www.netflix.com/browse'},
    'prime-video': {'label': 'Prime Video', 'note': 'SD/720p (Linux)', 'web': 'https://www.primevideo.com/'},
    'crunchyroll': {'label': 'Crunchyroll', 'note': 'Anime', 'web': 'https://www.crunchyroll.com/'},
    'spotify': {'label': 'Spotify', 'note': 'Musik',
                'argv': ['flatpak', 'run', 'com.spotify.Client', '--force-device-scale-factor={scale}']},
    'dolphin': {'label': 'Dolphin', 'note': 'GameCube & Wii', 'argv': ['flatpak', 'run', 'org.DolphinEmu.dolphin-emu'],
                'env': {'QT_SCALE_FACTOR': '{scale}'}},
}

USER_JS = '''// written by tv-home
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("media.eme.enabled", true);
user_pref("media.gmp-widevinecdm.visible", true);
user_pref("media.gmp-widevinecdm.enabled", true);
user_pref("media.autoplay.default", 0);
user_pref("media.ffmpeg.vaapi.enabled", false);
user_pref("gfx.webrender.all", true);
'''


def config() -> dict:
    try:
        return json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return {'apps': list(APPS)}


def mood() -> dict:
    try:
        return json.loads(MOOD.read_text())
    except (OSError, ValueError):
        return {}


def state() -> dict:
    cfg = config()
    apps = [{'id': a, 'label': APPS[a]['label'], 'note': APPS[a]['note']} for a in cfg.get('apps', []) if a in APPS]
    return {'apps': apps, 'mood': mood(), 'jellyfin_url': cfg.get('jellyfin_url')}


def screen_scale() -> int:
    """Web pages are laid out for about 1920 pixels across; a 4K TV shows them at twice the size."""
    try:
        out = subprocess.run(['xrandr', '--current'], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1
    m = re.search(r'current (\d+) x (\d+)', out)
    return max(1, round(int(m.group(1)) / 1920)) if m else 1


def profile(app: str, ua: str | None = None, scale: int | None = None) -> Path:
    p = PROFILES / app
    p.mkdir(parents=True, exist_ok=True)
    scale = screen_scale() if scale is None else scale
    prefs = (USER_JS + (f'user_pref("general.useragent.override", "{ua}");\n' if ua else '')
             + f'user_pref("layout.css.devPixelsPerPx", "{scale}.0");\n')
    if not (p / 'user.js').exists() or (p / 'user.js').read_text() != prefs:
        (p / 'user.js').write_text(prefs)
    return p


def app_argv(app: str, scale: int | None = None) -> list[str]:
    spec = APPS[app]
    scale = screen_scale() if scale is None else scale
    if 'web' in spec:
        return FIREFOX + ['--new-instance', '--profile', str(profile(app, spec.get('ua'), scale)), '--kiosk', spec['web']]
    return [a.format(scale=scale) for a in spec['argv']]


def app_env(app: str, scale: int | None = None) -> dict:
    scale = screen_scale() if scale is None else scale
    return {**os.environ, **{k: v.format(scale=scale) for k, v in APPS[app].get('env', {}).items()}}


class Launcher:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=8)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.proc = None
        subprocess.run(['xdotool', 'search', '--name', 'tv-home', 'windowactivate'], capture_output=True)

    def launch(self, app: str) -> None:
        self.stop()
        scale = screen_scale()
        self.proc = subprocess.Popen(app_argv(app, scale), env=app_env(app, scale), start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


LAUNCHER = Launcher()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                   "script-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ('/', '/index.html'):
            self.send(200, (HERE / 'tvhome/index.html').read_bytes(), 'text/html; charset=utf-8')
        elif self.path == '/state.json':
            self.send(200, json.dumps(state()).encode(), 'application/json')
        elif self.path.startswith('/wallpaper.svg'):
            sys.path.insert(0, str(HERE))
            import mood as moodlib
            m = mood()
            body = moodlib.wallpaper_svg(moodlib.validate(m)) if m else '<svg xmlns="http://www.w3.org/2000/svg"/>'
            self.send(200, body.encode(), 'image/svg+xml')
        else:
            self.send(404, b'not found', 'text/plain')

    def do_POST(self):
        if self.headers.get('X-TV-Home') != '1':
            return self.send(403, b'forbidden', 'text/plain')
        parts = self.path.strip('/').split('/')
        if parts == ['home']:
            LAUNCHER.stop()
            return self.send(200, b'{}', 'application/json')
        if len(parts) == 2 and parts[0] == 'launch' and parts[1] in APPS and parts[1] in config().get('apps', []):
            LAUNCHER.launch(parts[1])
            return self.send(200, b'{}', 'application/json')
        self.send(404, b'not found', 'text/plain')


def serve() -> int:
    ThreadingHTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
    return 0


def browser() -> int:
    for _ in range(60):  # wait for the server
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{PORT}/state.json', timeout=2).read()
            break
        except OSError:
            time.sleep(1)
    while True:
        subprocess.run(FIREFOX + ['--new-instance', '--profile', str(profile('home')), '--kiosk',
                                  f'http://127.0.0.1:{PORT}/'])
        time.sleep(2)


def home() -> int:
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/home', method='POST', headers={'X-TV-Home': '1'}, data=b'')
    urllib.request.urlopen(req, timeout=10).read()
    return 0


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    sys.exit({'serve': serve, 'browser': browser, 'home': home}.get(cmd, lambda: print(__doc__) or 2)())

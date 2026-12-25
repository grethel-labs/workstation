"""The phone format follows what the holders' browser pages ask for (part of desktop_watch.py).

A phone's page asks for `ws-format/<width>x<height>`, any other page for `ws-format/desktop`; KasmVNC
logs both (nothing is served there). A person only ever changes their own session: the console only while it is theirs and nobody
streams it, else their own browser session.
"""
from __future__ import annotations

import json
import pwd
import subprocess
from pathlib import Path

import phone_format
import provision

REQUESTS = '/run/workstation-phone.json'
ENABLED = '/etc/workstation/phone-format'
TIDY_EVERY = 3  # ticks


def mirrored(name: str) -> str | None:
    """The display of NAME's browser session when it copies the console, else None."""
    xstartup = provision.p(f'{provision.home(name)}/.vnc/xstartup')
    return own_display(name) if xstartup.exists() and 'kasmxproxy' in xstartup.read_text() else None


def own_display(name: str) -> str | None:
    env = provision.p(f'/etc/workstation/kasm/{name}.env')
    if not env.exists():
        return None
    return next((f':{line.split("=", 1)[1].strip()}' for line in env.read_text().splitlines()
                 if line.startswith('WS_DISPLAY=')), None)


def console_holder() -> str | None:
    conf = provision.p(provision.LIGHTDM_CONF)
    for line in conf.read_text().splitlines() if conf.exists() else []:
        if line.startswith('autologin-user='):
            return line.split('=', 1)[1].strip()
    return None


def primary_group(name: str) -> int:
    return pwd.getpwnam(name).pw_gid


class Watcher:
    def __init__(self):
        path = Path(REQUESTS)
        try:
            self.wanted = {k: v if v == 'desktop' else tuple(v) for k, v in json.loads(path.read_text()).items()}
        except (OSError, ValueError):
            self.wanted = {}
        self.done: dict[str, tuple] = {}
        self.ticks = 0

    def want(self, name: str, value) -> None:
        self.wanted[name] = value
        Path(REQUESTS).write_text(json.dumps(self.wanted))

    def target(self, name: str) -> tuple[str, dict, str | None] | None:
        """(display, session environment, mirror display) of the session NAME's page shows."""
        mirror = mirrored(name)
        if mirror is None:
            wanted = own_display(name)
        elif console_holder() == name:
            wanted = ':0'
        else:
            return None
        for env in provision.session_envs(name):
            if env.get('DISPLAY', '').split('.')[0] == wanted:
                return wanted, env, mirror
        return None

    def run(self, name: str, env: dict, *args: str) -> int:
        # setpriv, not runuser: no PAM session, so this every few seconds writes nothing to the journal
        argv = ['setpriv', f'--reuid={name}', f'--regid={primary_group(name)}', '--init-groups', '--inh-caps=-all', '--',
                'env', *[f'{k}={v}' for k, v in env.items()], f'HOME={provision.home(name)}', f'USER={name}', f'LOGNAME={name}',
                'timeout', '60', 'python3', '-I', f'{provision.LIB}/phone_format.py', *args]
        return subprocess.run(argv, check=False).returncode

    def has_state(self, name: str, display: str) -> bool:
        number = ''.join(c for c in display if c.isdigit())
        return provision.p(f'{provision.home(name)}/.local/share/workstation/phone-format-{number}.json').exists()

    def step(self, name: str) -> None:
        found = self.target(name)
        if found is None:
            return  # no session yet (the console is just changing hands), or not theirs
        display, env, mirror = found
        want = self.wanted.get(name, 'desktop')
        if want == 'desktop':
            self.done.pop(name, None)
            if self.has_state(name, display):
                self.run(name, env, 'restore')
            return
        args = [str(want[0]), str(want[1]), *(['--mirror', mirror] if mirror else [])]
        if self.done.get(name) != (want, display):
            if display == ':0' and provision.sunshine_busy():
                print(f'phone format of {name}: the console is streamed, nothing changes', flush=True)
                self.want(name, 'desktop')
            elif self.run(name, env, 'set', *args) == 0:
                self.done[name] = (want, display)
        elif self.ticks % TIDY_EVERY == 0 and self.run(name, env, 'tidy', *args) == phone_format.RESTORED_ELSEWHERE:
            self.want(name, 'desktop')

    def tick(self, names: list[str], requests: list[tuple[str, object]]) -> None:
        for name, value in requests:
            self.want(name, value)
        holder = console_holder()
        for name in names:
            # the console moved on: the former holder's wish is over
            if name != holder and self.wanted.get(name, 'desktop') != 'desktop' and mirrored(name):
                self.want(name, 'desktop')
            try:
                self.step(name)
            except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
                print(f'phone format of {name}: {exc}', flush=True)
        self.ticks += 1

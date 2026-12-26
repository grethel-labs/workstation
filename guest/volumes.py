"""Data volumes (a persistent /home, a shared /workspace, a /library for large data) and the workspace projects: pure rules, no side effects."""
from __future__ import annotations

import re

# name -> (disk serial set by the host, file system label, mount point). Must match workstation/config.py VOLUMES.
VOLUMES = {'home': ('WSHOME', 'ws-home', '/home'), 'workspace': ('WSWORKSPACE', 'ws-workspace', '/workspace'),
           'library': ('WSLIBRARY', 'ws-library', '/library')}
GROUP_RE = re.compile(r'^[a-z][a-z0-9_-]{0,30}$')
URL_RE = re.compile(r'^https://[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?(/[A-Za-z0-9._~%+-]+){1,8}/?$')
PATH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}(/[A-Za-z0-9][A-Za-z0-9._-]{0,63}){0,3}$')
FSTAB_MARK = '# workstation volume'


class Invalid(ValueError):
    pass


def validate(doc: dict) -> None:
    """Check the 'volumes' (list of names) and 'workspace' (group, projects) parts of the guest document."""
    names = doc.setdefault('volumes', [])
    if not isinstance(names, list) or not set(names) <= set(VOLUMES) or len(set(names)) != len(names):
        raise Invalid(f'volumes: expected distinct names of {", ".join(VOLUMES)}')
    ws = doc.setdefault('workspace', None)
    if ws is None:
        return
    if not isinstance(ws, dict) or not GROUP_RE.fullmatch(str(ws.get('group', ''))):
        raise Invalid('workspace.group: expected a group name')
    projects = ws.setdefault('projects', [])
    if not isinstance(projects, list) or len(projects) > 128:
        raise Invalid('workspace.projects: expected a list')
    for item in projects:
        if (not isinstance(item, dict) or not URL_RE.fullmatch(str(item.get('url', '')))
                or not PATH_RE.fullmatch(str(item.get('path', ''))) or any(x.startswith('.') for x in item['path'].split('/'))):
            raise Invalid('workspace.projects: each needs an https url and a plain relative path')
    paths = [i['path'] for i in projects]
    if len(set(paths)) != len(paths):
        raise Invalid('workspace.projects: paths must be unique')


def fstab_line(name: str) -> str:
    serial, label, mount = VOLUMES[name]
    # nofail: a missing disk must not stop the boot; health reports a volume that is not mounted.
    return f'LABEL={label} {mount} ext4 defaults,nofail,x-systemd.device-timeout=30 0 2 {FSTAB_MARK} {name}'


def merge_fstab(text: str, names: list[str]) -> str:
    """The fstab with exactly one managed line per volume (replacing earlier managed lines for them)."""
    keep = [line for line in text.splitlines() if not any(line.rstrip().endswith(f'{FSTAB_MARK} {n}') for n in names)]
    return '\n'.join(keep + [fstab_line(n) for n in names]) + '\n'


def device_for(lsblk_json: dict, serial: str) -> str | None:
    """The path of the disk with this serial in `lsblk -J -d -o PATH,SERIAL` output."""
    found = [d['path'] for d in lsblk_json.get('blockdevices', []) if d.get('serial') == serial]
    return found[0] if len(found) == 1 else None

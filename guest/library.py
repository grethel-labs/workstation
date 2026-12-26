"""Point programs at the library volume (/library/<user>), only where nothing would become invisible."""
from __future__ import annotations

import os
import stat

MARK = '# written by the workstation service: large data on the library disk'
# program -> (folder below the home where it keeps data by default, variable, folder below /library/<user>)
ENV_PROGRAMS = {
    'huggingface': ('.cache/huggingface/hub', 'HF_HUB_CACHE', 'huggingface/hub'),  # not HF_HOME: the token stays home
    'ollama': ('.ollama/models', 'OLLAMA_MODELS', 'ollama/models'),
}
PODMAN_STORAGE = '.local/share/containers/storage'
PODMAN_FILES = ('storage.conf', 'containers.conf')  # below ~/.config/containers

PROFILE = '''# written by the workstation service
f="/etc/workstation/library/$(id -un).env"
if [ -r "$f" ]; then set -a; . "$f"; set +a; fi
unset f
'''
GENERATOR = '''#!/bin/sh
# written by the workstation service: the same variables for the person's user services
cat "/etc/workstation/library/$(id -un).env" 2>/dev/null
exit 0
'''


def has_content(base: str, rel: str) -> bool:
    """Whether base/rel holds something: a folder with entries. A link or anything odd on the way counts as
    something (it is the person's own arrangement); nothing is followed."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(base, flags)
    except FileNotFoundError:
        return False
    try:
        for part in rel.split('/'):
            try:
                nfd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                return False
            except OSError:
                return True
            os.close(fd)
            fd = nfd
        with os.scandir(fd) as entries:
            return any(True for _ in entries)
    finally:
        os.close(fd)


def exists_below(base: str, rel: str) -> bool:
    """Whether base/rel exists as anything, a link included."""
    try:
        return stat.S_IFMT(os.lstat(os.path.join(base, rel)).st_mode) != 0
    except OSError:
        return False


def parse_env(text: str | None) -> dict[str, str]:
    return dict(line.split('=', 1) for line in (text or '').splitlines() if '=' in line and not line.startswith('#'))


def settings(user: str, *, hf: bool, ollama: bool, podman: str | None,
             before: dict[str, str]) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """(variables, podman files, what to tell per program). hf/ollama: the default folder holds data.
    podman: None (nothing there), 'ours', 'theirs' (own settings) or 'data'. before: variables set earlier;
    what was pointed at the library once stays there, or its data there would become invisible."""
    env, files, notes = {}, {}, {}
    base = f'/library/{user}'
    for program, data in (('huggingface', hf), ('ollama', ollama)):
        default, var, target = ENV_PROGRAMS[program]
        if var in before or not data:
            env[var] = f'{base}/{target}'
            notes[program] = f'library: {base}/{target}'
        else:
            notes[program] = f'stays in ~/{default}: there is data already'
    if podman in (None, 'ours'):
        files = {'storage.conf': f'{MARK}\n[storage]\ndriver = "overlay"\ngraphroot = "{base}/containers/storage"\n',
                 'containers.conf': f'{MARK}\n[engine]\nvolume_path = "/home/{user}/{PODMAN_STORAGE}/volumes"\n'}
        notes['podman'] = f'library: images in {base}/containers/storage; volumes stay in the home'
    elif podman == 'theirs':
        notes['podman'] = 'stays: there are own settings in ~/.config/containers'
    else:
        notes['podman'] = f'stays in ~/{PODMAN_STORAGE}: there is data already'
    return env, files, notes

"""Backup repositories: create one, list its points. Backup and restore themselves are not built yet."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

from . import reader
from .config import Config, ConfigError, Workstation

# restic's exit codes
NO_REPOSITORY, WRONG_PASSWORD = 10, 12


class BackupError(RuntimeError):
    """The repository cannot be used."""


def open_sessions(cfg: Config, pve, ws: Workstation, state: Path):
    return reader.session(cfg, pve, ws.repository, reader.runner_for(cfg, state), state)


def _failed(ws: Workstation, what: str, answer: dict, password: str) -> BackupError:
    lines = answer.get('stderr', '').replace(password, '***').strip().splitlines()
    last = lines[-1] if lines else ''
    try:
        last = json.loads(last)['message']
    except (ValueError, KeyError, TypeError):
        pass
    return BackupError(f'{ws.name}: {what} failed (restic exit {answer.get("code")}): {str(last)[:300]}')


def create_repository(ws: Workstation, session) -> dict:
    """Make the repository, and its password when there is none, without ever overwriting either."""
    ref, made = ws.repository.password, False
    try:
        password = ref.resolve()
    except ConfigError as exc:
        missing = 'HTTP 404' in str(exc) or 'is missing' in str(exc)
        if ref.kind != 'openbao' or not missing:
            raise
        password, made = secrets.token_urlsafe(32), True
    probe = session.restic(['cat', 'config'], password)
    code = probe['code']
    if made:
        if code != NO_REPOSITORY:
            raise BackupError(f'{ws.name}: no password is kept at {ref}, and the address is not an empty one '
                              f'(restic exit {code}); nothing was made. If the repository exists, point '
                              f'backup.repository.password at its password.')
        from .openbao import write_secret_field
        write_secret_field(ref.bao, ref.value, password)  # kept first: a repository must never outlive its password
        if ref.resolve() != password:
            raise BackupError(f'{ws.name}: {ref} does not return the password just written; no repository was made')
    if code == NO_REPOSITORY:
        answer = session.restic(['init'], password)
        if answer['code'] != 0:
            raise _failed(ws, 'creating the repository', answer, password)
        state = 'created'
    elif code == 0:
        state = 'exists already'
    elif code == WRONG_PASSWORD:
        raise BackupError(f'{ws.name}: the repository exists and {ref} is not its password; nothing was changed')
    else:
        raise _failed(ws, 'reaching the repository', probe, password)
    return {'repository': state, **({'password': 'made and kept in OpenBao'} if made else {})}


def points(ws: Workstation, session) -> list[dict]:
    """The backup points of this workstation, oldest first."""
    password = ws.repository.password.resolve()
    answer = session.restic(['snapshots', '--json', '--host', ws.name], password)
    if answer['code'] == NO_REPOSITORY:
        raise BackupError(f'{ws.name}: the repository does not exist yet; create it with backup --create-repository')
    if answer['code'] != 0:
        raise _failed(ws, 'listing the points', answer, password)
    found = [s for s in json.loads(answer['stdout'] or '[]') if s.get('hostname') == ws.name]
    return [{'id': s['short_id'], 'time': s['time'], 'tags': s.get('tags') or []}
            for s in sorted(found, key=lambda s: s['time'])]

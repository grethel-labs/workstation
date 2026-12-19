"""The master password of a user's password manager (vault_unlock: auto), kept in OpenBao.

The guest never sees it: it only needs to know that the user opted in. The password is made here, at
the first request, with enough randomness for a master password, and shown to its owner through
`service vault-password`, which prints it once to the terminal.
"""
from __future__ import annotations

import secrets

from .config import ConfigError, Config
from .openbao import read_secret, write_secret_field


def vault_password(cfg: Config, workstation: str, user: str) -> tuple[str, bool]:
    """(password, created): the stored master password of USER, made first when there is none."""
    ws = next((w for w in cfg.workstations if w.name == workstation), None)
    if ws is None:
        raise ConfigError(f'no workstation named {workstation}')
    account = next((u for u in ws.users if u.name == user), None)
    if account is None:
        raise ConfigError(f'{workstation} has no user {user}')
    if account.vault_unlock != 'auto' or account.vault_password is None:
        raise ConfigError(f'{workstation}/{user}: vault_unlock is off; set it to auto first')
    ref = account.vault_password
    try:
        return read_secret(cfg.openbao, ref.value), False
    except ConfigError as exc:
        if 'is missing' not in str(exc) and 'HTTP 404' not in str(exc):
            raise
    value = secrets.token_urlsafe(24)  # 32 characters, 192 bits
    write_secret_field(cfg.openbao, ref.value, value)
    return value, True

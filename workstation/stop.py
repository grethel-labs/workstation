"""SIGTERM is how systemd ends a run (systemctl stop, shutting the machine down). Left to Python the process would be
gone at once; here the run ends by raising, so that it stops its reader, takes the disks from it and removes its
snapshot, and what already gives something back is finished first."""
from __future__ import annotations

import contextlib
import signal

_asked = None   # the signal that asked for the end, once one did
_waiting = False  # it is still to be acted on: a cleanup is running
_finishing = 0


def _raise(signum: int):
    raise SystemExit(128 + signum)


def _stop(signum, frame) -> None:
    global _asked, _waiting
    if _asked:  # asked again, it must not break off the cleanup
        return
    _asked = signum
    if _finishing:
        _waiting = True
    else:
        _raise(signum)


def listen() -> None:
    global _asked, _waiting
    _asked, _waiting = None, False
    signal.signal(signal.SIGTERM, _stop)


@contextlib.contextmanager
def finishing():
    """Around what gives things back: a SIGTERM that arrives meanwhile takes effect after it."""
    global _finishing, _waiting
    _finishing += 1
    try:
        yield
    finally:
        _finishing -= 1
        if _waiting and not _finishing:
            _waiting = False
            _raise(_asked)

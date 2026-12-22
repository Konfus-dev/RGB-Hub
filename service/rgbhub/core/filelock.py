# SPDX-License-Identifier: GPL-3.0-or-later
"""An advisory lock for a file that several programs write.

`with locked(path):` holds an exclusive lock on `<path>.lock` (fcntl.flock; on
Windows msvcrt.locking of its first byte). Every program that writes `path`
takes it around its read-change-replace, so none undoes another's change.
Readers need no lock: the file is replaced in one step. The .lock file stays:
removing it would let two programs each hold "the" lock.

Konfusion, which writes our settings.json for the settings page, does exactly
the same (its Hub/konfusion/filelock.py). Change neither without the other.
"""

import errno
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

RETRY_SECONDS = 0.01
_HELD = (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


class LockTimeout(TimeoutError):
    """Another program held the lock all the time."""


def _try_lock(file) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in _HELD:
            return False
        raise
    return True


def _unlock(file) -> None:
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


@contextmanager
def locked(path: Path, timeout: float = 2.0) -> Iterator[None]:
    """Hold the lock of `path` (its folder is made if needed). LockTimeout
    after `timeout` seconds; another OSError if there can be no lock file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with open(path.with_name(path.name + ".lock"), "a+b") as file:
        while not _try_lock(file):
            if time.monotonic() >= deadline:
                raise LockTimeout(f"{path.name} is being written by another program")
            time.sleep(RETRY_SECONDS)
        try:
            yield
        finally:
            _unlock(file)

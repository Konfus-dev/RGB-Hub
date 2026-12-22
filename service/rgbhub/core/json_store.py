# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings kept in a plain JSON file.

Every platform uses it. The file holds only what differs from the defaults,
so it stays short and easy to edit by hand:

    {
        "lcd-brightness": 60,
        "auto-idle-colour": "#00AA00"
    }

The hub is not the only one writing it: the owner edits it, and Konfusion
writes it for the settings page. So a write takes the file's lock
(filelock.py), changes only the one setting in what the file says at that
moment, and keeps every entry it does not understand. A file it cannot read
is never replaced.

Fits core.interfaces.Settings.
"""

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .filelock import LockTimeout, locked
from .settings_schema import DEFAULTS, valid

log = logging.getLogger(__name__)

# These change all the time and are not the owner's choices, so they live in
# memory only and never touch the disk.
VOLATILE = ("status", "focused-app")

# How long a write waits for another program that is writing the file.
LOCK_WAIT_S = 2.0


def write_file(path: Path, text: str, sync: bool = False) -> None:
    """Replace `path` in one step, so nobody ever reads a half-written file.
    `sync`: be sure it is on the disk before returning."""
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        file.write(text)
        if sync:
            file.flush()
            os.fsync(file.fileno())
    os.replace(temporary, path)


def as_text(values: dict[str, Any]) -> str:
    """What the settings file looks like."""
    return json.dumps(values, indent=4, sort_keys=True) + "\n"


class JsonSettings:
    def __init__(self, path: Path, defaults: dict[str, Any] | None = None):
        """`defaults` overrides the standard defaults for this platform."""
        self._path = Path(path)
        self._defaults = {**DEFAULTS, **(defaults or {})}
        self._warned: set[str] = set()  # problems already reported for the file as it is now
        self._last_text: str | None = None
        self._unreadable = False  # there is a file, but we do not know what is in it
        self._kept: dict[str, Any] = {}  # entries in the file that we do not use
        self._lock_stuck = False  # another program held the lock for all of LOCK_WAIT_S
        self._saved: dict[str, Any] = self._read({})  # what the file says
        self._volatile: dict[str, Any] = {}
        self._subscribers: list[Callable[[str], None]] = []

    def get(self, key: str) -> Any:
        if key in self._volatile:
            return self._volatile[key]
        return self._saved.get(key, self._defaults[key])

    def set(self, key: str, value: Any) -> None:
        if key in VOLATILE:
            if value != self.get(key):
                self._volatile[key] = value
                self._tell(key)
            return
        before = self._values()
        try:
            with locked(self._path, 0 if self._lock_stuck else LOCK_WAIT_S):
                self._lock_stuck = False
                # A front end may have saved the file a moment ago, before our
                # watch noticed. Writing what we last read would undo its change.
                self._saved = self._read(self._saved)
                if value != self.get(key):
                    self._saved[key] = value
                    self._write()
        except (OSError, RecursionError) as error:
            if isinstance(error, LockTimeout):
                # It may hang for good; do not wait for it again at every setting.
                self._lock_stuck = True
            log.warning("Could not save %s ('%s' is not saved): %s", self._path, key, error)
            self._saved[key] = value  # what was asked for still happens now
        # Only now that the lock is free: whoever is told may set something too.
        self._tell_changes(before, last=key)

    def subscribe(self, callback: Callable[[str], None]) -> None:
        self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[str], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def reload(self) -> None:
        """Read the file again (after someone edited it) and report changes."""
        before = self._values()
        self._saved = self._read(self._saved)
        self._tell_changes(before)

    def _values(self) -> dict[str, Any]:
        return {key: self.get(key) for key in self._defaults}

    def _tell_changes(self, before: dict[str, Any], last: str = "") -> None:
        """Report every setting that is no longer as in `before`, `last` last."""
        changed = [key for key in self._defaults if self.get(key) != before[key]]
        for key in sorted(changed, key=lambda key: key == last):
            self._tell(key)

    def _tell(self, key: str) -> None:
        for callback in list(self._subscribers):
            callback(key)

    def _warn(self, message: str, *args) -> None:
        """Log a problem with the file once, not at every re-read of the same contents."""
        text = message % args
        if text not in self._warned:
            self._warned.add(text)
            log.warning("%s: %s", self._path, text)

    def _read(self, fallback: dict[str, Any]) -> dict[str, Any]:
        """The file's contents, keeping only known keys with sensible values.

        A file that cannot be understood at all (caught half-saved, or with a
        typo in it) changes nothing: `fallback`, the last good settings, stays.
        """
        self._unreadable = False
        try:
            text = self._path.read_text()
        except FileNotFoundError:
            self._kept = {}
            return {}
        except (OSError, ValueError) as error:
            self._unreadable = True
            self._warn("cannot be read (%s); keeping the previous settings", error)
            return fallback
        if text != self._last_text:
            self._last_text = text
            self._warned.clear()  # a changed file may have new problems, or none
        # An empty file is no more use to us, but there is nothing in it to lose.
        self._unreadable = bool(text.strip())
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as error:
            self._warn("is not valid JSON (%s); keeping the previous settings", error)
            return fallback
        if not isinstance(data, dict):
            self._warn("should contain one { ... } object; keeping the previous settings")
            return fallback
        self._unreadable = False
        good = {}
        for key, value in data.items():
            if key.startswith("_"):
                continue  # a front end's own note (EmuBox's "_seen"): kept, not used
            if key in VOLATILE:
                continue
            if key not in self._defaults:
                self._warn("unknown setting '%s' ignored (check the spelling)", key)
                continue
            if not valid(key, value, self._defaults[key]):
                self._warn("'%s' ignored: wrong kind of value", key)
                continue
            good[key] = value
        self._kept = {k: v for k, v in data.items() if k not in good and k not in VOLATILE}
        return good

    def _write(self) -> None:
        """Save the settings. Only while holding the lock, right after _read()."""
        if self._unreadable:
            self._warn("changes are not saved until the file is repaired")
            return
        changed = {k: v for k, v in self._saved.items() if v != self._defaults[k]}
        write_file(self._path, as_text({**self._kept, **changed}))

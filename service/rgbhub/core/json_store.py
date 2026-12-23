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
import time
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

# On Windows a file cannot be replaced while another program reads it, which takes it
# a moment. Short: the hub's loop stands still meanwhile.
REPLACE_WAITS_S = (0.01, 0.02, 0.04)
_sleep = time.sleep


def write_file(path: Path, text: str, sync: bool = False) -> None:
    """Replace `path` in one step, so nobody ever reads a half-written file.
    An existing file's permissions stay. `sync`: be sure it is on the disk
    before returning."""
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o7777)  # before anything is in it
        file.write(text)
        if sync:
            file.flush()
            os.fsync(file.fileno())
    for wait_s in REPLACE_WAITS_S:
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            _sleep(wait_s)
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
        # Set, but not in the file yet: key -> (value, what the file said then)
        self._unsaved: dict[str, tuple[Any, Any]] = {}
        self._volatile: dict[str, Any] = {}
        self._subscribers: list[Callable[[str], None]] = []

    def get(self, key: str) -> Any:
        if key in self._volatile:
            return self._volatile[key]
        if key in self._unsaved:
            return self._unsaved[key][0]
        return self._in_file(key)

    def set(self, key: str, value: Any) -> None:
        if key in VOLATILE:
            if value != self.get(key):
                self._volatile[key] = value
                self._tell(key)
            return
        before = self._values()
        self._save({key: value})
        # Only now that the lock is free: whoever is told may set something too.
        self._tell_changes(before, last=key)

    def save_pending(self) -> None:
        """Try again to save what could not be saved. Call it now and then."""
        if self._unsaved:
            self.reload()

    def _save(self, new: dict[str, Any]) -> None:
        """Save `new`, and whatever could not be saved before. If that fails,
        those values are still used, and saved later: at the next set(),
        reload() or save_pending()."""
        try:
            with locked(self._path, 0 if self._lock_stuck else LOCK_WAIT_S):
                self._lock_stuck = False
                # A front end may have saved the file a moment ago, before our
                # watch noticed. Writing what we last read would undo its change.
                self._load()
                wanted = {**{key: value for key, (value, _) in self._unsaved.items()}, **new}
                saved = {**self._saved, **wanted}
                if any(value != self._in_file(key) for key, value in wanted.items()):
                    self._write(saved)
                self._saved = saved
                self._unsaved.clear()
        except (OSError, RecursionError) as error:
            if isinstance(error, LockTimeout):
                # It may hang for good; do not wait for it again at every setting.
                self._lock_stuck = True
            self._load()
            for key, value in new.items():
                log.warning("Could not save %s ('%s' is not saved yet): %s", self._path, key, error)
                self._unsaved[key] = (value, self._in_file(key))

    def _load(self) -> None:
        """Read the file. Where it changed since a value could not be saved,
        that change is the newer one, and ours is dropped."""
        self._saved = self._read(self._saved)
        for key, (_, in_file) in list(self._unsaved.items()):
            if self._in_file(key) != in_file:
                del self._unsaved[key]

    def _in_file(self, key: str) -> Any:
        return self._saved.get(key, self._defaults[key])

    def subscribe(self, callback: Callable[[str], None]) -> None:
        self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[str], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def reload(self) -> None:
        """Read the file again (after someone edited it) and report changes."""
        before = self._values()
        self._load()
        if self._unsaved:
            self._save({})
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
            text = self._path.read_text(encoding="utf-8")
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
                self._warn("'%s' ignored: not a value it can have", key)
                continue
            good[key] = value
        self._kept = {k: v for k, v in data.items() if k not in good and k not in VOLATILE}
        return good

    def _write(self, values: dict[str, Any]) -> None:
        """Save `values`. Only while holding the lock, right after _load()."""
        if self._unreadable:
            raise OSError("changes are saved once the file is repaired")
        changed = {k: v for k, v in values.items() if v != self._defaults[k]}
        write_file(self._path, as_text({**self._kept, **changed}))

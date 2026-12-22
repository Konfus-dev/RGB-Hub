# SPDX-License-Identifier: GPL-3.0-or-later
"""Carry the settings of earlier versions over to settings.json, once.

RGB-Hub on GNOME used to keep its settings in dconf, under
/org/gnome/shell/extensions/rgbhub/. Before that it was OmenRGB-Controller,
with .../omenrgb/ and ~/.config/omenrgb/. As long as there is no
settings.json, whichever of the two has settings is read with the standard
tool (`dconf dump`) and written to settings.json. What is in dconf is left
as it is, so an older version still finds it; what is changed there later is
taken over as well, unless settings.json was changed too.

dconf holds only what was ever changed; a setting it does not list was at its
default, and still is: the defaults are the same.
"""

import hashlib
import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from gi.repository import GLib

from ...core.filelock import locked
from ...core.json_store import VOLATILE, as_text, write_file
from ...core.settings_schema import DEFAULT_KEYS, DEFAULTS, migrate, valid

log = logging.getLogger(__name__)

OLD_PATH = "/org/gnome/shell/extensions/omenrgb/"
NEW_PATH = "/org/gnome/shell/extensions/rgbhub/"

# Not the owner's choices: what the hub and the extension reported, and a request.
NOT_KEPT = (*VOLATILE, "default-action")

# The entry in settings.json that says which settings in dconf it was made from.
# The settings store and Konfusion keep it, as they keep every "_..." entry.
FINGERPRINT = "_from-dconf"

# What GNOME checked besides the type; it used the default for anything else.
ALLOWED = {"lcd-brightness": range(0, 101), "lcd-fit": ("fill", "fit")}

DCONF_TIMEOUT_S = 10
DATABASE_STARTS_WITH = b"GVariant"


class MigrationError(Exception):
    """There may be old settings, but they could not be carried over (now)."""


def dconf_dump(path: str, database: Path | None = None, run=subprocess.run) -> str:
    """What `dconf dump` prints for one folder; empty if it holds nothing.
    `database` and `run` are only for tests."""
    database = database or Path(GLib.get_user_config_dir()) / "dconf" / "user"
    # For a database it cannot read, dconf prints nothing and reports success,
    # just as for one without our settings. So look at the file ourselves.
    try:
        with open(database, "rb") as file:
            start = file.read(len(DATABASE_STARTS_WITH))
    except FileNotFoundError:
        return ""  # nothing was ever kept in dconf
    except OSError as error:
        raise MigrationError(f"dconf's database cannot be read: {error}") from error
    if start != DATABASE_STARTS_WITH:
        raise MigrationError(f"dconf's database {database} is damaged")
    try:
        return run(
            ["dconf", "dump", path],
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=DCONF_TIMEOUT_S,
        ).stdout
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        detail = (getattr(error, "stderr", None) or "").strip()
        raise MigrationError(f"dconf dump failed: {error} {detail}".rstrip()) from error


def parse_dump(text: str) -> dict[str, Any]:
    """`dconf dump` output of one folder as {key: Python value}."""
    if text.strip() and not text.startswith("["):
        raise MigrationError("dconf dump printed something other than settings")
    values, bad, group = {}, [], ""
    # Not splitlines(): a value may hold other line separators (U+2028).
    for line in text.split("\n"):
        if line.startswith("["):
            group = line
        key, equals, value = line.partition("=")
        if group != "[/]" or not equals:
            continue
        try:
            values[key] = GLib.Variant.parse(None, value, None, None).unpack()
        except GLib.Error:
            bad.append(key)
    if bad and not values:
        raise MigrationError("no value that dconf dump printed could be read")
    for key in bad:
        log.warning("Old setting %s could not be read; skipped", key)
    return values


def _usable(values: dict[str, Any]) -> dict[str, Any]:
    """The owner's choices among `values` that the hub understands."""
    good = {}
    for key, value in values.items():
        if key in NOT_KEPT or key not in DEFAULTS:
            continue
        if valid(key, value) and (key not in ALLOWED or value in ALLOWED[key]):
            good[key] = value
        else:
            log.warning("Old setting %s skipped: not a value it can have", key)
    return good


def old_settings(dump: Callable[[str], str]) -> dict[str, Any]:
    """The settings to start with, from RGB-Hub's folder in dconf, else from
    OmenRGB-Controller's. Only reads."""
    values = _usable(parse_dump(dump(NEW_PATH)))
    if values:
        return values
    values = _usable(migrate(parse_dump(dump(OLD_PATH))))
    if values:
        # The look the owner had made is the obvious first Default.
        look = {key: values.get(key, DEFAULTS[key]) for key in DEFAULT_KEYS}
        values["default-look"] = json.dumps(look, sort_keys=True)
    return values


def _choices(values: dict[str, Any]) -> dict[str, Any]:
    """What the owner chose among `values`: their settings that are not the default."""
    return {
        key: value
        for key, value in values.items()
        if key in DEFAULTS and key not in NOT_KEPT and value != DEFAULTS[key]
    }


def _fingerprint(values: dict[str, Any]) -> str:
    """The same for the same choices, whether they are in dconf or in the file."""
    return hashlib.sha256(json.dumps(_choices(values), sort_keys=True).encode()).hexdigest()


def _entries(settings_file: Path) -> dict[str, Any]:
    """Everything in the file if we made it from dconf, else nothing."""
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}  # the settings store reports what is wrong with it
    return data if isinstance(data, dict) and isinstance(data.get(FINGERPRINT), str) else {}


def migrate_once(settings_file: Path, dump: Callable[[str], str] = dconf_dump) -> None:
    """Make `settings_file` from the old settings if it is not there yet.

    Without old settings nothing is written. MigrationError if they could not
    be read or written; nothing is written then either, so that a later start
    can still do it. With a file there already, see _take_over_again()."""
    new_folder = settings_file.parent
    old_folder = new_folder.with_name("omenrgb")
    try:
        if old_folder.is_dir() and not new_folder.exists():
            shutil.move(old_folder, new_folder)
            log.info("Moved %s to %s", old_folder, new_folder)
        if not os.path.lexists(settings_file):  # a link that leads nowhere now is a file too
            _take_over(settings_file, dump)
            return
    except OSError as error:
        raise MigrationError(str(error)) from error
    try:
        _take_over_again(settings_file, dump)
    except (MigrationError, OSError) as error:
        log.warning("Did not look for newer settings in dconf: %s", error)


def _take_over(settings_file: Path, dump: Callable[[str], str]) -> None:
    values = old_settings(dump)
    if not values:
        return
    with locked(settings_file):
        if os.path.lexists(settings_file):
            return
        # On the disk for sure: after a power cut, an empty file here would
        # look as if this had been done.
        data = {**_choices(values), FINGERPRINT: _fingerprint(values)}
        write_file(settings_file, as_text(data), sync=True)
    log.info("Took over %d settings from dconf into %s", len(data) - 1, settings_file)


def _take_over_again(settings_file: Path, dump: Callable[[str], str]) -> None:
    """Take over what the owner changed in dconf since the last time.

    That happens when an update went back to an older version for a while,
    which has its settings in dconf. Only for a file we made (it has a
    fingerprint) and only if its settings were not changed as well."""
    if not _entries(settings_file):
        return
    values = _usable(parse_dump(dump(NEW_PATH)))
    now = _fingerprint(values)
    if not values:
        return  # dconf was emptied, not changed
    with locked(settings_file):
        data = _entries(settings_file)
        if not data or data[FINGERPRINT] == now:
            return
        unchanged = _fingerprint(data) == data[FINGERPRINT]
        if unchanged:
            others = {k: v for k, v in data.items() if k not in DEFAULTS or k in NOT_KEPT}
            data = {**others, **_choices(values)}
        # Also when the file is kept: this change in dconf has been dealt with.
        write_file(settings_file, as_text({**data, FINGERPRINT: now}), sync=True)
    if unchanged:
        log.info("Took over the settings changed in an older version into %s", settings_file)
    else:
        log.warning(
            "Settings were changed in an older version of RGB Hub and in %s. "
            "Keeping the ones in the file.",
            settings_file,
        )

# SPDX-License-Identifier: GPL-3.0-or-later
"""The hub's status report as a file, for a front end in another program.

The "status" setting lives in memory only (see json_store.py). Where the
settings page runs outside the hub (Konfusion shows it), it reads this file
instead: the same JSON object, or {} while the hub is starting or not running.
"""

import logging
from collections.abc import Callable
from pathlib import Path

from .interfaces import Settings
from .json_store import write_file

log = logging.getLogger(__name__)


def attach(settings: Settings, path: Path) -> Callable[[], None]:
    """Write "status" to `path` whenever it changes. Returns a function that
    stops that and leaves {} there.

    {} is written at once as well. A hub that was killed left its last report,
    and until this one has opened its devices that would pass for its own."""
    written: str | None = None
    failed = False

    def write(report: str) -> None:
        nonlocal written, failed
        if report == written:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_file(path, report + "\n")
        except OSError as error:
            if not failed:  # once, not at every change
                log.warning("Could not write %s: %s", path, error)
            failed = True
            return
        written, failed = report, False

    def on_change(key: str) -> None:
        if key == "status":
            write(settings.get("status"))

    def detach() -> None:
        settings.unsubscribe(on_change)
        write("{}")

    write("{}")
    settings.subscribe(on_change)
    return detach

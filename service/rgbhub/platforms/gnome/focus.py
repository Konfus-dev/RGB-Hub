# SPDX-License-Identifier: GPL-3.0-or-later
"""Which app is in focus on GNOME, as reported by our Shell extension.

Only GNOME Shell knows, so the extension (frontends/gnome-shell) writes the
app's id (such as firefox.desktop; nothing when no app has focus) to a small
file in the session's runtime folder, and this copies it into "focused-app".
Either side may start first: both make the folder.
"""

import logging
from collections.abc import Callable
from pathlib import Path

from ...core.interfaces import Runtime, Settings

log = logging.getLogger(__name__)


def watch(runtime: Runtime, settings: Settings, path: Path) -> Callable[[], None]:
    """Keep "focused-app" the same as the file at `path`. Returns a function
    that stops watching."""

    def read() -> None:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []  # nothing reported (yet)
        settings.set("focused-app", lines[0].strip() if lines else "")

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        log.warning("Auto mode cannot follow the app in focus: %s", error)
    stop = runtime.watch_file(str(path), read)
    read()
    return stop

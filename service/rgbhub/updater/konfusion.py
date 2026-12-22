# SPDX-License-Identifier: GPL-3.0-or-later
"""Tell Konfusion how RGB-Hub is doing, on a Windows PC that has it.

Used by the hub and the updater on Windows; it is in this folder because the
updater runs from a copy of it alone. Konfusion's own library is loaded by file
path, from where its Shared/konfusion_find.py looks too. Without Konfusion, or
with a library that is broken or too old, nothing is told and nothing fails.
"""

import importlib.util
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("rgbhub.updater")

TOOL = "rgbhub"  # our id there


def _hub_dir(base: Path) -> Path:
    """The installed version's folder; `base` is %LOCALAPPDATA%\\Konfusion-app."""
    try:
        name = json.loads((base / "current.json").read_text(encoding="utf-8"))["current"]
        if re.fullmatch(r"[0-9a-z][0-9a-z._-]{0,63}", name) and ".." not in name:
            folder = base / "versions" / name / "hub"
            if folder.is_dir():
                return folder
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return base / "hub"


def load_client(local_appdata: Path):
    """The konfusion_client module, or None: from the folder Konfusion names to
    the programs it starts, else from the installed Konfusion."""
    folders = [_hub_dir(Path(local_appdata) / "Konfusion-app")]
    if os.environ.get("KONFUSION_TOOL") and os.environ.get("KONFUSION_HUB"):
        folders.insert(0, Path(os.environ["KONFUSION_HUB"]))
    for folder in folders:
        path = folder / "konfusion_client.py"
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("konfusion_client", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        except (Exception, SystemExit) as e:  # broken or half-written
            log.info("cannot use %s: %r", path, e)
    return None


def tell(local_appdata: Path, kind: str, *texts: str) -> None:
    """Call the client's `kind` ("ok", "problem" or "notify") with `texts`, if there is one."""
    client = load_client(local_appdata)
    if client is None:
        return
    try:
        getattr(client, kind)(*texts, tool=TOOL)
    except (Exception, SystemExit) as e:
        log.info("Konfusion was not told %r: %r", texts, e)

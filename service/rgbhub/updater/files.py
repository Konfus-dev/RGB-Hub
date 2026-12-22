# SPDX-License-Identifier: GPL-3.0-or-later
"""Writing files of the install so that they are never seen half written."""

import os
from pathlib import Path


def write_file(path: Path, data: bytes) -> None:
    """Write beside `path` first, then replace it in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.new")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def replace_if_different(data: bytes, path: Path) -> bool:
    """Make `path` hold `data`; False if it did already."""
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    write_file(path, data)
    return True

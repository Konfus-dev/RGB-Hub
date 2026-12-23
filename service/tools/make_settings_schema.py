# SPDX-License-Identifier: GPL-3.0-or-later
"""Write frontends/web/settings-schema.json from core/settings_schema.py.

    python service/tools/make_settings_schema.py          (after changing a setting)
    python service/tools/make_settings_schema.py --check  (exit 1 if the file is old)

Konfusion checks what the settings page saves against that file.
"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "frontends" / "web" / "settings-schema.json"
sys.path.insert(0, str(REPO / "service"))  # this checkout's, whatever is installed

from rgbhub.core.settings_schema import (  # noqa: E402
    DEFAULTS,
    PERCENTAGES,
    READ_ONLY,
    TABLE_VALUES,
)

KINDS = {bool: "bool", int: "int", str: "str", list: "list", dict: "table"}


def schema() -> dict:
    keys = {}
    for key, default in DEFAULTS.items():
        spec = {"type": KINDS[type(default)]}
        if key in TABLE_VALUES:
            spec["of"] = KINDS[TABLE_VALUES[key]]
        spec["default"] = default
        if key in PERCENTAGES:
            spec.update(min=0, max=100)
        if key in READ_ONLY:
            spec["writable"] = False
        keys[key] = spec
    return {"version": 1, "keys": keys}


def main(argv: list[str], file: Path = FILE) -> int:
    text = json.dumps(schema(), indent=4) + "\n"
    if "--check" not in argv:
        file.write_text(text, encoding="utf-8", newline="\n")
        return 0
    if file.is_file() and file.read_text(encoding="utf-8") == text:
        return 0
    print(f"{file} is old. Run: python service/tools/make_settings_schema.py")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

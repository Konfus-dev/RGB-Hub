# SPDX-License-Identifier: GPL-3.0-or-later
"""Install this version of RGB Hub for Konfusion, on Ubuntu.

Konfusion runs it as you, from a folder with the files of a commit it checked the
signature of, which is deleted afterwards:

    KONFUSION_COMMIT=<commit> KONFUSION_PLUGINS=<folder> python3 -I install/konfusion/install.py

All the work is in rgbhub/updater/install.py (`install_managed`) of these same files.
"""

import os
import sys
from pathlib import Path


def main() -> int:
    if os.geteuid() == 0:
        print("RGB Hub is installed for your own account, not for root", file=sys.stderr)
        return 2
    commit = os.environ.get("KONFUSION_COMMIT")
    if not commit:
        print("KONFUSION_COMMIT is not set: only Konfusion runs this", file=sys.stderr)
        return 2
    sys.dont_write_bytecode = True  # the folder is not ours to add to
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    tree = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(tree / "service"))
    from rgbhub.updater.install import main as install

    return install(["--platform", "gnome", "--managed", "--tree", str(tree), "--sha", commit])


if __name__ == "__main__":
    sys.exit(main())

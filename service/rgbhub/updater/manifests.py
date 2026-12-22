# SPDX-License-Identifier: GPL-3.0-or-later
"""The files that tell Konfusion about RGB Hub (`<plugins>/<tool>.toml`).

A version carries them as templates (`install/konfusion/linux/`, `windows/`) with
`@ROOT@` where the install folder goes. The first ones are written when a PC is
moved to Konfusion; from then on each version brings its own, and only the ones
that are there are replaced: a tool Konfusion does not have stays away."""

import json
import re
import tomllib
from pathlib import Path

from rgbhub.updater import UpdateError
from rgbhub.updater.files import write_file

FOLDERS = {"gnome": "linux", "windows": "windows"}
LEFT_OVER = re.compile(r"@[A-Z][A-Z0-9_]*@")


def _fill(text: str, root: str) -> str:
    if "'" in root:  # cannot stand in a '...' string: use "..." for those
        return re.sub(
            r"'([^'\n]*@ROOT@[^'\n]*)'",
            lambda m: json.dumps(m[1].replace("@ROOT@", root), ensure_ascii=False),
            text,
        )
    return text.replace("@ROOT@", root)


def render(version: Path, root: Path | str, platform: str) -> dict[str, str]:
    """{tool: manifest} of a version, checked; empty for a version from before Konfusion."""
    texts = {}
    folder = Path(version) / "install" / "konfusion" / FOLDERS.get(platform, platform)
    for path in sorted(folder.glob("*.toml")):
        text = _fill(path.read_text(encoding="utf-8"), str(root))
        try:
            data = tomllib.loads(text)
        except ValueError as e:
            raise UpdateError(f"the manifest {path.name} of this version is damaged: {e}") from e
        if LEFT_OVER.search(str(data)):
            raise UpdateError(f"the manifest {path.name} of this version has a gap not filled in")
        texts[path.stem] = text
    return texts


def present(plugins: Path | None, texts: dict[str, str]) -> dict[Path, bytes]:
    """The manifests that are there now, of the tools in `texts`."""
    found = {}
    for name in texts if plugins is not None else ():
        path = Path(plugins) / f"{name}.toml"
        if path.is_file():
            found[path] = path.read_bytes()
    return found


def write(plugins: Path | None, texts: dict[str, str]) -> None:
    """Replace the manifests that are there and differ."""
    for path, old in present(plugins, texts).items():
        new = texts[path.stem].encode("utf-8")
        if new != old:
            write_file(path, new)


def put_back(saved: dict[Path, bytes]) -> None:
    for path, data in saved.items():
        if path.read_bytes() != data:
            write_file(path, data)

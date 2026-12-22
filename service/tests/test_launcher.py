# SPDX-License-Identifier: GPL-3.0-or-later
"""The "RGB Hub" app-grid launcher on GNOME, which opens its page in Konfusion: the
.desktop, the icon, and who installs them."""

import configparser
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from test_layouts import A, B, gnome, make_version

REPO = Path(__file__).resolve().parents[2]
SHELL = REPO / "frontends" / "gnome-shell"
DESKTOP = REPO / "install/konfusion/rgbhub-konfusion.desktop"
ICON = SHELL / "icons/hicolor/scalable/apps/io.github.konfus_dev.RGBHub.svg"
APP_ID = "io.github.konfus_dev.RGBHub"


def test_desktop_entry_has_exactly_the_agreed_values():
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(DESKTOP, encoding="utf-8")
    assert dict(parser["Desktop Entry"]) == {
        "Type": "Application",
        "Name": "RGB Hub",
        "Comment": "Lights and cooler screen for the OMEN PC and IQUNIX keyboard",
        "Exec": ('python3 "@HOME@/.local/share/konfusion/hub/konfusion_client.py" open rgbhub'),
        "Icon": APP_ID,
        "Categories": "Settings;HardwareSettings;",
        "Keywords": "RGB;lights;LCD;OMEN;keyboard;",
        "StartupNotify": "true",
    }


@pytest.mark.skipif(shutil.which("desktop-file-validate") is None, reason="not installed")
def test_desktop_entry_validates(tmp_path):
    filled = tmp_path / "rgbhub.desktop"
    filled.write_text(DESKTOP.read_text().replace("@HOME@", "/home/me"))
    done = subprocess.run(
        ["desktop-file-validate", str(filled)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_icon_is_valid_svg_with_a_square_viewbox():
    root = ET.parse(ICON).getroot()
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    _, _, w, h = (float(x) for x in root.get("viewBox").split())
    assert w == h


def _version(layout, sha, marker):
    v = make_version(layout.root, sha)
    for name in (
        "install/konfusion/rgbhub-konfusion.desktop",
        f"frontends/gnome-shell/icons/hicolor/scalable/apps/{APP_ID}.svg",
    ):
        (v / name).parent.mkdir(parents=True, exist_ok=True)
        (v / name).write_text(f"# {marker} @HOME@\n")
    return v


@pytest.fixture
def layout(tmp_path):
    layout = gnome(tmp_path, applications=tmp_path / "applications", icons=tmp_path / "icons")
    layout.managed = True
    return layout


def _paths(layout):
    return (
        layout.applications / f"{APP_ID}.desktop",
        layout.icons / "hicolor/scalable/apps" / f"{APP_ID}.svg",
    )


def test_managed_activate_installs_and_refreshes_the_launcher(layout):
    entry, icon = _paths(layout)
    layout.activate(_version(layout, A, "one"))
    assert entry.read_text() == f"# one {Path.home()}\n" and "one" in icon.read_text()
    layout.activate(_version(layout, B, "two"))
    assert "two" in entry.read_text() and "two" in icon.read_text()
    assert not list(entry.parent.glob(".*.new"))


def test_managed_activate_leaves_an_unchanged_launcher_alone(layout):
    entry, icon = _paths(layout)
    layout.activate(_version(layout, A, "same"))
    old = (entry.stat().st_ino, icon.stat().st_ino)
    layout.activate(_version(layout, B, "same"))
    assert (entry.stat().st_ino, icon.stat().st_ino) == old


def test_without_konfusion_there_is_no_launcher_and_the_dead_one_goes(layout):
    layout.managed = False
    entry, icon = _paths(layout)
    layout.activate(_version(layout, A, "one"))
    assert not entry.exists() and not icon.exists()
    for path in (entry, icon):
        path.parent.mkdir(parents=True)
    icon.write_text("<svg/>")
    entry.write_text("[Desktop Entry]\nExec=some-other-program\n")  # the owner's own
    layout.activate(_version(layout, B, "two"))
    assert entry.exists()
    entry.write_text("[Desktop Entry]\nExec=gnome-extensions prefs rgbhub@konfus-dev.github.io\n")
    layout.activate(layout.root / "versions" / B)
    assert not entry.exists() and not icon.exists()

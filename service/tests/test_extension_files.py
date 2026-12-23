# SPDX-License-Identifier: GPL-3.0-or-later
"""What GNOME gets from RGB Hub: an extension that only reports the focused
app, and an installer without a window, a button or a settings schema.

(The extension itself needs GNOME Shell to run; here it is only read.)"""

import json
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXTENSION = REPO / "frontends" / "gnome-shell" / "rgbhub@konfus-dev.github.io"
INSTALLER = REPO / "install" / "install-user.sh"
SAYS = "Konfusion manages RGB Hub on this PC; use Konfusion's Settings"


def test_extension_files_have_no_ui():
    assert sorted(p.name for p in EXTENSION.iterdir()) == ["extension.js", "metadata.json"]
    source = (EXTENSION / "extension.js").read_text()
    for gone in ("QuickToggle", "quickSettings", "getSettings", "openPreferences", "prefs.js"):
        assert gone not in source, gone
    metadata = json.loads((EXTENSION / "metadata.json").read_text())
    assert "settings-schema" not in metadata
    assert metadata["uuid"] == EXTENSION.name


def test_the_extension_writes_where_the_hub_reads():
    source = (EXTENSION / "extension.js").read_text()
    assert "[GLib.get_user_runtime_dir(), 'rgbhub', 'focused-app']" in source
    # An empty text would not be written at all (GJS passes it on as "no contents").
    assert "encode(`${id}\\n`)" in source
    from gi.repository import GLib

    from rgbhub.platforms import gnome

    runtime = Path(GLib.get_user_runtime_dir())
    assert gnome.default_focus_file() == runtime / "rgbhub" / "focused-app"


def test_nothing_needs_the_settings_schema_any_more():
    assert "glib-compile-schemas" not in (REPO / "systemd" / "rgbhub.service").read_text()
    script = INSTALLER.read_text()
    for gone in ("glib-compile-schemas", "rgbhub.desktop", "$icons", "$applications"):
        assert gone not in script, gone
    subprocess.run(["bash", "-n", str(INSTALLER)], check=True)


def run_installer(tmp_path, *args):
    """The installer in an empty home, with nothing on PATH that could reach
    the real session: without git it cannot get past its first step."""
    programs = tmp_path / "bin"
    programs.mkdir(exist_ok=True)
    for name in ("dirname", "mkdir", "readlink", "basename"):
        if not (programs / name).exists():
            (programs / name).symlink_to(shutil.which(name))
    env = {"HOME": str(tmp_path / "home"), "PATH": str(programs)}
    env["XDG_RUNTIME_DIR"] = env["DBUS_SESSION_BUS_ADDRESS"] = str(tmp_path / "none")
    return subprocess.run(
        [shutil.which("bash"), str(INSTALLER), *args], env=env, capture_output=True, text=True
    )


def test_installer_leaves_a_pc_with_konfusion_to_konfusion(tmp_path):
    client = tmp_path / "home/.local/share/konfusion/hub/konfusion_client.py"
    client.parent.mkdir(parents=True)
    client.touch()
    done = run_installer(tmp_path)
    assert done.returncode == 0 and SAYS in done.stdout
    assert os.listdir(tmp_path / "home/.local/share") == ["konfusion"]  # nothing was done
    done = run_installer(tmp_path, "--standalone")
    assert SAYS not in done.stdout and "has no 'main' branch" in done.stderr


def test_standalone_is_refused_while_konfusion_runs_rgb_hub(tmp_path):
    """Otherwise two hubs and two OpenRGB servers would run."""
    manifest = tmp_path / "home/.config/konfusion/plugins/rgbhub.toml"
    manifest.parent.mkdir(parents=True)
    manifest.touch()
    for args in (["--standalone"], ["--standalone", "--dev"]):
        done = run_installer(tmp_path, *args)
        assert done.returncode == 1 and "main" not in done.stderr
        assert "Switch RGB Hub off in Konfusion's Settings first" in done.stderr
        # For who removed Konfusion and has that file left.
        assert f"If Konfusion is no longer installed, delete {manifest}" in done.stderr
        assert os.listdir(tmp_path / "home") == [".config"]  # nothing was done
    manifest.unlink()
    assert "has no 'main' branch" in run_installer(tmp_path, "--standalone").stderr


def test_installer_goes_on_without_konfusion(tmp_path):
    (tmp_path / "home").mkdir()
    done = run_installer(tmp_path)
    assert SAYS not in done.stdout and "has no 'main' branch" in done.stderr

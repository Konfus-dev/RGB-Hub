# SPDX-License-Identifier: GPL-3.0-or-later
import pytest

from rgbhub.core.json_store import JsonSettings


@pytest.fixture(autouse=True)
def own_folders(monkeypatch, tmp_path):
    """What the Windows code writes goes to a folder of the test's own, and
    nothing reports to the Konfusion of this PC."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    for name in ("TOOL", "HUB", "INBOX", "PLUGINS", "COMMIT", "SOURCE", "USER"):
        monkeypatch.delenv(f"KONFUSION_{name}", raising=False)


@pytest.fixture
def settings(tmp_path):
    """The hub's settings, in a file of the test's own."""
    return JsonSettings(tmp_path / "settings.json")

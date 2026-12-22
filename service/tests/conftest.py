# SPDX-License-Identifier: GPL-3.0-or-later
import pytest

from rgbhub.core.json_store import JsonSettings


@pytest.fixture
def settings(tmp_path):
    """The hub's settings, in a file of the test's own."""
    return JsonSettings(tmp_path / "settings.json")

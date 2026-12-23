# SPDX-License-Identifier: GPL-3.0-or-later
"""The hub's status report as a file, for a front end in another program."""

import json

from rgbhub.core import status_file
from rgbhub.core.json_store import JsonSettings


def attached(tmp_path, monkeypatch):
    settings = JsonSettings(tmp_path / "settings.json")
    path = tmp_path / "state" / "rgbhub" / "status.json"  # the folder is made as needed
    writes, write = [], status_file.write_file

    def counted(target, text):
        writes.append(text)
        write(target, text)

    monkeypatch.setattr(status_file, "write_file", counted)
    return settings, path, writes, status_file.attach(settings, path)


def test_status_file_written_on_change_only(tmp_path, monkeypatch):
    settings, path, writes, _detach = attached(tmp_path, monkeypatch)
    settings.set("status", '{"devices": []}')
    settings.set("status", '{"devices": []}')
    settings.set("lcd-brightness", 10)
    assert len(writes) == 2 and json.loads(path.read_text()) == {"devices": []}
    settings.set("status", '{"devices": [1]}')
    assert json.loads(path.read_text()) == {"devices": [1]}
    assert [p.name for p in path.parent.iterdir()] == ["status.json"]  # no leftovers


def test_the_report_of_a_killed_hub_goes_at_once(tmp_path, monkeypatch):
    path = tmp_path / "state" / "rgbhub" / "status.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"devices": [1]}')
    attached(tmp_path, monkeypatch)
    assert json.loads(path.read_text()) == {}


def test_status_cleared_on_stop(tmp_path, monkeypatch):
    settings, path, _writes, detach = attached(tmp_path, monkeypatch)
    settings.set("status", '{"devices": []}')
    detach()
    assert json.loads(path.read_text()) == {}
    settings.set("status", '{"devices": [1]}')
    assert json.loads(path.read_text()) == {}  # nobody listens any more


def test_a_folder_that_cannot_be_written_is_logged_once(tmp_path, monkeypatch, caplog):
    settings, path, _writes, detach = attached(tmp_path, monkeypatch)
    path.unlink()
    path.parent.rmdir()
    path.parent.parent.rmdir()
    path.parent.parent.write_text("a file where the folder belongs")
    settings.set("status", '{"devices": []}')
    settings.set("status", '{"devices": [1]}')
    assert sum("status.json" in r.getMessage() for r in caplog.records) == 1
    path.parent.parent.unlink()
    settings.set("status", '{"devices": [2]}')
    assert json.loads(path.read_text()) == {"devices": [2]}
    detach()

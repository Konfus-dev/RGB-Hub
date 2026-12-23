# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from pathlib import Path

import pytest

from rgbhub.core import json_store
from rgbhub.core.json_store import JsonSettings, write_file
from rgbhub.core.settings_schema import DEFAULTS


def test_missing_file_gives_defaults(tmp_path):
    store = JsonSettings(tmp_path / "settings.json")
    assert store.get("lcd-brightness") == 80 and store.get("zone-colours") == {}
    assert all(store.get(key) == default for key, default in DEFAULTS.items())


def test_platform_can_have_its_own_defaults(tmp_path):
    store = JsonSettings(tmp_path / "settings.json", defaults={"auto-lcd": False})
    assert store.get("auto-lcd") is False


def test_values_come_from_the_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30, "auto-idle-colour": "#00AA00"}))
    store = JsonSettings(path)
    assert store.get("lcd-brightness") == 30 and store.get("auto-idle-colour") == "#00AA00"


def test_set_saves_and_tells_subscribers(tmp_path):
    path = tmp_path / "dir" / "settings.json"  # the folder is created as needed
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    store.set("lcd-brightness", 55)
    assert seen == ["lcd-brightness"]
    assert json.loads(path.read_text()) == {"lcd-brightness": 55}  # only what differs from defaults
    store.set("lcd-brightness", 55)
    assert seen == ["lcd-brightness"]  # unchanged: nobody is told again
    store.unsubscribe(seen.append)
    store.set("lcd-brightness", 60)
    assert seen == ["lcd-brightness"]


def test_status_and_focus_are_kept_in_memory_not_in_the_file(tmp_path):
    # They change constantly; the file is for the owner's choices.
    path = tmp_path / "settings.json"
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    store.set("status", '{"lcd": true}')
    store.set("focused-app", "/userdata/roms/snes/Game.zip")
    assert store.get("focused-app") == "/userdata/roms/snes/Game.zip"
    assert seen == ["status", "focused-app"] and not path.exists()


def test_reload_picks_up_edits_made_by_hand(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    path.write_text(json.dumps({"lcd-brightness": 30, "device-brightness": {"OMEN-PC": 40}}))
    store.reload()
    assert seen == ["device-brightness"] and store.get("device-brightness") == {"OMEN-PC": 40}


def test_bad_files_and_bad_values_fall_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ this is not json")
    assert JsonSettings(path).get("lcd-brightness") == 80
    path.write_text(json.dumps({"lcd-brightness": "loud", "no-such-setting": 1, "lcd-fit": "fit"}))
    store = JsonSettings(path)
    assert store.get("lcd-brightness") == 80 and store.get("lcd-fit") == "fit"
    path.write_text(json.dumps(["not", "an", "object"]))
    assert JsonSettings(path).get("lcd-brightness") == 80


def test_a_broken_file_keeps_the_previous_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    path.write_text('{"lcd-brightness": 3')  # caught half-saved, or a typo
    store.reload()
    assert store.get("lcd-brightness") == 30 and seen == []  # nothing snapped back to defaults
    path.write_text(json.dumps({"lcd-brightness": 40}))
    store.reload()
    assert store.get("lcd-brightness") == 40 and seen == ["lcd-brightness"]


def test_a_deleted_file_means_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store = JsonSettings(path)
    path.unlink()
    store.reload()
    assert store.get("lcd-brightness") == 80


def test_values_inside_tables_are_checked_too(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "zone-colours": {"RAM/Stick 1": 255},  # a number where a colour belongs
                "device-modes": {"RAM": ["Static"]},  # a list where a name belongs
                "device-brightness": {"OMEN-PC": "loud"},  # text where a number belongs
                "device-enabled": {"OMEN-PC": 1},  # a number where on/off belongs
                "auto-devices": {"OMEN-PC": False},
                "lcd-recent-images": ["a.png", 3],
                "device-speeds": {"RAM": 50},
            }
        )
    )
    store = JsonSettings(path)
    for key in ("zone-colours", "device-modes", "device-brightness", "device-enabled"):
        assert store.get(key) == {}, key
    assert store.get("lcd-recent-images") == []
    assert store.get("device-speeds") == {"RAM": 50}
    assert store.get("auto-devices") == {"OMEN-PC": False}


def test_problems_are_reported_once_per_version_of_the_file(tmp_path, caplog):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightnes": 30}))  # misspelt
    store = JsonSettings(path)
    for _ in range(5):
        store.reload()
    assert sum("lcd-brightnes" in r.getMessage() for r in caplog.records) == 1
    path.write_text(json.dumps({"lcd-brightnes": 31}))
    store.reload()
    assert sum("lcd-brightnes" in r.getMessage() for r in caplog.records) == 2


def test_a_front_ends_own_notes_are_kept_when_writing(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"_seen": {"omen_x": "1"}, "lcd-brightness": 30}))
    store = JsonSettings(path)
    store.set("default-action", "save")
    data = json.loads(path.read_text())
    assert data["_seen"] == {"omen_x": "1"} and data["default-action"] == "save"


def test_saving_keeps_a_front_ends_edit_not_yet_reloaded(tmp_path):
    # A front end saves the file; before our watch notices, the hub saves a
    # setting of its own. The front end's change must survive, and be heard.
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    path.write_text(json.dumps({"lcd-brightness": 30, "device-brightness": {"OMEN-PC": 40}}))
    store.set("default-action", "")  # unchanged: nothing written, but the edit is read
    store.set("default-look", '{"lcd-brightness": 30}')
    data = json.loads(path.read_text())
    assert data["device-brightness"] == {"OMEN-PC": 40} and "default-look" in data
    assert seen == ["device-brightness", "default-look"]


def test_a_file_that_cannot_be_read_is_never_replaced(tmp_path, caplog):
    # Hand-edited with a typo in it, and the hub saves something of its own:
    # writing what we have (at start: only defaults) would wipe the owner's file.
    path = tmp_path / "settings.json"
    for text in ('{"zone-colours": {"RAM/Stick 1": "#DC8ADD"},}', '["not", "an", "object"]'):
        path.write_text(text)
        store = JsonSettings(path)
        store.set("default-look", '{"lcd-brightness": 30}')
        assert path.read_text() == text
        assert store.get("default-look") == '{"lcd-brightness": 30}'  # still used meanwhile
        assert any("not saved yet" in r.getMessage() for r in caplog.records)
        path.write_text('{"lcd-brightness": 40}')  # repaired
        store.set("lcd-fit", "fit")
        assert json.loads(path.read_text()) == {
            "lcd-brightness": 40,
            "lcd-fit": "fit",
            "default-look": '{"lcd-brightness": 30}',  # saved after all
        }


def test_an_empty_file_can_be_written_again(tmp_path):
    # Left by a power cut: there is nothing in it to keep.
    path = tmp_path / "settings.json"
    path.write_text("")
    JsonSettings(path).set("lcd-brightness", 40)
    assert json.loads(path.read_text()) == {"lcd-brightness": 40}


def test_entries_we_do_not_understand_are_kept_when_writing(tmp_path):
    # A misspelt key, or one of a newer version we went back from.
    path = tmp_path / "settings.json"
    odd = {"lcd-brightnes": 30, "lcd-fit": 5, "ring-colour": "#FF0000"}
    path.write_text(json.dumps({**odd, "status": "{}"}))
    store = JsonSettings(path)
    store.set("lcd-brightness", 40)
    assert json.loads(path.read_text()) == {**odd, "lcd-brightness": 40}
    store.set("lcd-fit", "fit")
    store.set("lcd-fit", "fill")  # the default again: the bad value does not come back
    assert "lcd-fit" not in json.loads(path.read_text())


def test_the_files_mode_is_kept(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{}")
    path.chmod(0o600)
    JsonSettings(path).set("lcd-brightness", 40)
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_hand_written_file_is_utf8_whatever_the_locale(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / "settings.json"
    path.write_text('{"lcd-image": "/bilder/k\u00fcche.png"}', encoding="utf-8")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path;"
        "from rgbhub.core.json_store import JsonSettings;"
        "print(ascii(JsonSettings(Path(sys.argv[2])).get('lcd-image')))"
    )
    service = str(Path(__file__).resolve().parents[1])
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    done = subprocess.run(
        [sys.executable, "-B", "-c", code, service, str(path)],
        env=env, capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert done.stdout.strip() == r"'/bilder/k\xfcche.png'"


def open_elsewhere(monkeypatch, times):
    """On Windows a file that another program has open cannot be replaced."""
    replace, tries, waits = os.replace, [], []

    def refused(source, target):
        tries.append(target)
        if len(tries) <= times:
            raise PermissionError(13, "Access is denied")
        replace(source, target)

    monkeypatch.setattr(json_store.os, "replace", refused)
    monkeypatch.setattr(json_store, "_sleep", waits.append)
    return tries, waits


def refuse_the_clearing_write(monkeypatch, file):
    """The first write that would clear "default-action" fails: a program has the file open."""
    replace, refused = os.replace, []

    def once(source, target):
        clears = Path(target) == file and "default-action" not in Path(source).read_text()
        if clears and "default-action" in file.read_text() and len(refused) < 4:
            refused.append(target)  # four tries are one write
            raise PermissionError(13, "Access is denied")
        replace(source, target)

    monkeypatch.setattr(json_store.os, "replace", once)
    monkeypatch.setattr(json_store, "_sleep", lambda _s: None)
    return refused


def test_write_waits_for_a_reader_to_finish(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    tries, waits = open_elsewhere(monkeypatch, times=2)
    write_file(path, "new")
    assert path.read_text() == "new" and len(tries) == 3 and len(waits) == 2


def test_write_gives_up_on_a_file_that_stays_open(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    path.write_text("old")
    _tries, waits = open_elsewhere(monkeypatch, times=99)
    with pytest.raises(PermissionError):
        write_file(path, "new")
    assert path.read_text() == "old"
    assert 0 < sum(waits) <= 0.1  # the hub's loop stands still meanwhile

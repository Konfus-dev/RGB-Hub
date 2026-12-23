# SPDX-License-Identifier: GPL-3.0-or-later
"""The settings GNOME kept (dconf) become ~/.config/rgbhub/settings.json, once.

Nothing here reads or writes the real settings: `dump` is a stand-in, or the
real `dconf dump` on a database made for the test."""

import ast
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from test_json_store import refuse_the_clearing_write

from rgbhub.core.interfaces import ManualRuntime
from rgbhub.core.json_store import JsonSettings
from rgbhub.core.settings_schema import DEFAULTS
from rgbhub.platforms import gnome
from rgbhub.platforms.gnome import gnome_migrate
from rgbhub.platforms.gnome.gnome_migrate import (
    FINGERPRINT,
    NEW_PATH,
    OLD_PATH,
    MigrationError,
    dconf_dump,
    migrate_once,
)
from rgbhub.platforms.linux.glib_runtime import GLibRuntime

LOOK = '{"device-modes": {"RAM": "Breathing"}, "lcd-image": "/pics/it\'s \\"me\\".jpg"}'

# Every key, as `dconf dump` prints it, and the value it stands for.
EVERY_KEY = {
    "device-enabled": ("{'OMEN-PC': true, 'IQUNIX-KEYBOARD': false}", None),
    "device-brightness": ("{'IQUNIX-KEYBOARD': 60}", None),
    "device-modes": ("{'HP Omen 30L': 'Static', 'RAM': 'Breathing'}", None),
    "zone-colours": ("{'HP Omen 30L/Omen Logo': '#DC8ADD', 'RAM/Stick 1': '#613583'}", None),
    "device-speeds": ("{'RAM': 35, 'HP Omen 30L': 0}", None),
    "device-min-brightness": ("{'RAM': 35}", None),
    "device-max-brightness": ("{'RAM': 90}", None),
    "lcd-enabled": ("false", False),
    "lcd-brightness": ("90", None),
    "lcd-image": (
        "\"/pics/it's \u201cü\u201d \\\\ \\\"x\\\" = [a] \U0001f600\u2028\\n\\u200b.jpg\"",
        "/pics/it's \u201cü\u201d \\ \"x\" = [a] \U0001f600\u2028\n\u200b.jpg",
    ),
    "lcd-fit": ("'fit'", "fit"),
    "lcd-recent-images": ("['/pics/a b.jpg', '/pics/c.png']", None),
    "auto-devices": ("{'OMEN-PC': true, 'IQUNIX-KEYBOARD': true}", None),
    "auto-lights": ("false", False),
    "auto-lcd": ("false", False),
    "auto-idle-image": ("'/pics/idle.gif'", "/pics/idle.gif"),
    "auto-idle-colour": ("'#00AA00'", "#00AA00"),
    "default-look": (
        "'" + LOOK.replace("\\", "\\\\").replace("'", "\\'") + "'",
        LOOK,
    ),
}


def text_of(**keys):
    return "[/]\n" + "".join(f"{key}={value}\n" for key, value in keys.items())


def dumps(new="", old=""):
    """A `dump`, and the list of paths it was asked for."""
    asked = []

    def dump(path):
        asked.append(path)
        return {NEW_PATH: new, OLD_PATH: old}[path]

    return dump, asked


def settings_in(file):
    """What the file says, without the note about what was taken over."""
    return {k: v for k, v in json.loads(file.read_text()).items() if k != FINGERPRINT}


@pytest.fixture
def file(tmp_path):
    return tmp_path / "config" / "rgbhub" / "settings.json"


def test_first_start_migrates_dconf_once(file):
    dump, asked = dumps(
        text_of(
            **{
                "lcd-brightness": "90",
                "zone-colours": "{'RAM/Stick 1': '#DC8ADD'}",
                "lcd-recent-images": "@as []",
                "status": "'{\"devices\": []}'",
                "focused-app": "'firefox.desktop'",
                "default-action": "'save'",
                "some-old-key": "5",
            }
        )
    )
    migrate_once(file, dump=dump)
    expected = {"lcd-brightness": 90, "zone-colours": {"RAM/Stick 1": "#DC8ADD"}}
    assert settings_in(file) == expected
    assert asked == [NEW_PATH]
    text = file.read_text()
    migrate_once(file, dump=dump)
    assert file.read_text() == text  # nothing new in dconf: nothing to do


def test_every_setting_keeps_its_value(file):
    known = set(DEFAULTS) - {"status", "focused-app", "default-action"}
    assert set(EVERY_KEY) == known  # a new setting needs a line here
    dump, _ = dumps(text_of(**{key: text for key, (text, _) in EVERY_KEY.items()}))
    migrate_once(file, dump=dump)
    settings = JsonSettings(file)
    for key, (text, value) in EVERY_KEY.items():
        # What was written as JSON-like text above reads the same in Python.
        plain = text.replace("true", "True").replace("false", "False")
        wanted = value if value is not None else ast.literal_eval(plain)
        assert settings.get(key) == wanted and wanted != DEFAULTS[key], key


def test_keys_dconf_does_not_list_or_holds_empty_are_the_defaults(file):
    empty = {
        "device-enabled": "@a{sb} {}",
        "device-speeds": "@a{si} {}",
        "zone-colours": "@a{ss} {}",
        "lcd-recent-images": "@as []",
        "lcd-image": "''",
        "lcd-enabled": "true",
        "lcd-brightness": "80",
        "default-look": "'{}'",
    }
    dump, _ = dumps(text_of(**empty))
    migrate_once(file, dump=dump)
    assert settings_in(file) == {}  # done is done, also when nothing differs
    settings = JsonSettings(file)
    assert all(settings.get(key) == default for key, default in DEFAULTS.items())


@pytest.mark.parametrize("text", ['{"lcd-brightness": 10}\n', "{ a typo", ""])
def test_existing_json_never_overwritten(file, text):
    file.parent.mkdir(parents=True)
    file.write_text(text)
    dump, asked = dumps(text_of(**{"lcd-brightness": "90"}))
    migrate_once(file, dump=dump)
    assert file.read_text() == text and asked == []


def test_a_link_to_a_missing_file_is_left_alone(file):
    file.parent.mkdir(parents=True)
    file.symlink_to("elsewhere.json")
    dump, asked = dumps(text_of(**{"lcd-brightness": "90"}))
    migrate_once(file, dump=dump)
    assert file.is_symlink() and asked == []


def test_a_file_written_meanwhile_is_kept(file):
    def dump(_path):
        file.parent.mkdir(parents=True)
        file.write_text('{"lcd-brightness": 10}')
        return text_of(**{"lcd-brightness": "90"})

    migrate_once(file, dump=dump)
    assert json.loads(file.read_text()) == {"lcd-brightness": 10}


def test_omenrgb_keys_migrated_when_no_rgbhub_keys(file):
    old_folder = file.parent.parent / "omenrgb"
    (old_folder / "lcd").mkdir(parents=True)
    dump, asked = dumps(
        text_of(**{"focused-app": "''", "status": "'{}'"}),  # not the owner's choices
        text_of(
            **{
                "auto-enabled": "true",
                "lights-brightness": "50",
                "lights-enabled": "false",
                "lcd-image": "'/pics/cat.png'",
            }
        ),
    )
    migrate_once(file, dump=dump)
    data = settings_in(file)
    look = json.loads(data.pop("default-look"))  # what they had is the first Default
    assert data == {
        "auto-devices": {"OMEN-PC": True, "IQUNIX-KEYBOARD": True},
        "device-brightness": {"OMEN-PC": 50},
        "device-enabled": {"OMEN-PC": False},
        "lcd-image": "/pics/cat.png",
    }
    assert look["device-brightness"] == {"OMEN-PC": 50} and look["lcd-brightness"] == 80
    assert asked == [NEW_PATH, OLD_PATH]
    assert (file.parent / "lcd").is_dir() and not old_folder.exists()


def test_no_old_settings_writes_nothing(file):
    dump, _ = dumps()
    migrate_once(file, dump=dump)
    assert not file.exists()


def test_bad_dconf_value_skipped_rest_kept(file, caplog):
    dump, _ = dumps(
        text_of(
            **{
                "device-modes": "{'RAM': ",  # not a value
                "zone-colours": "{'RAM/Stick 1': 255}",  # a number where a colour belongs
                "lcd-enabled": "1",
                "device-speeds": "{'RAM': 35.5}",
                "lcd-brightness": "150",  # GNOME read these two as the default too
                "lcd-fit": "'stretch'",
                "lcd-image": "'/pics/cat.png'",
            }
        )
    )
    migrate_once(file, dump=dump)
    assert settings_in(file) == {"lcd-image": "/pics/cat.png"}
    logged = " ".join(r.getMessage() for r in caplog.records)
    for key in ("device-modes", "zone-colours", "lcd-enabled", "device-speeds", "lcd-fit"):
        assert key in logged


def test_only_the_folder_asked_for_is_read(file):
    text = text_of(**{"lcd-brightness": "90"}) + "\n[sub]\nlcd-brightness=5\n"
    migrate_once(file, dump=dumps(text)[0])
    assert settings_in(file) == {"lcd-brightness": 90}


@pytest.mark.parametrize("text", ["something went wrong", "[/]\nlcd-fit=fi\nlcd-image='/pi"])
def test_unreadable_output_writes_nothing_so_a_later_start_can_try_again(file, text):
    with pytest.raises(MigrationError):
        migrate_once(file, dump=dumps(text)[0])
    assert not file.exists()
    migrate_once(file, dump=dumps(text_of(**{"lcd-brightness": "90"}))[0])
    assert settings_in(file) == {"lcd-brightness": 90}


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_a_folder_that_cannot_be_written_is_a_failed_migration(file):
    file.parent.mkdir(parents=True)
    file.parent.chmod(0o500)
    try:
        with pytest.raises(MigrationError):
            migrate_once(file, dump=dumps(text_of(**{"lcd-brightness": "90"}))[0])
        migrate_once(file, dump=dumps()[0])  # nothing to carry over: no reason to stop
    finally:
        file.parent.chmod(0o700)
    assert list(file.parent.iterdir()) == []


# --- back to an older version, and forward again -----------------------------------


def start(file, **keys):
    migrate_once(file, dump=dumps(text_of(**{k.replace("_", "-"): v for k, v in keys.items()}))[0])


def test_a_look_changed_after_going_back_is_taken_over_again(file):
    start(file, lcd_brightness="90", lcd_fit="'fit'")
    store = JsonSettings(file)  # the hub runs, clears a request, and is asked nothing else
    store.set("default-action", "save")
    store.set("default-action", "")
    data = json.loads(file.read_text())
    file.write_text(json.dumps({**data, "_note": [1], "newer-setting": 5}))
    # The older version ran, and the owner chose another look in its window.
    start(file, lcd_brightness="40", zone_colours="{'RAM/Stick 1': '#00FF00'}", status="'{}'")
    expected = {
        "lcd-brightness": 40,
        "zone-colours": {"RAM/Stick 1": "#00FF00"},
        "_note": [1],
        "newer-setting": 5,
    }
    assert settings_in(file) == expected
    start(file, lcd_brightness="50")  # and the same once more
    assert settings_in(file) == {"lcd-brightness": 50, "_note": [1], "newer-setting": 5}


def test_everything_back_to_its_default_is_taken_over_too(file):
    start(file, lcd_brightness="90")
    start(file, lcd_brightness="80")
    assert settings_in(file) == {}


def test_only_the_owners_choices_in_dconf_count(file):
    start(file, lcd_brightness="90", focused_app="'a'", status="'{}'")
    text = file.read_text()
    start(file, lcd_brightness="90", focused_app="'b'", default_action="'save'", lcd_fit="'fill'")
    assert file.read_text() == text


def test_changed_on_both_sides_keeps_the_file_and_says_so_once(file, caplog):
    start(file, lcd_brightness="90")
    JsonSettings(file).set("lcd-fit", "fit")
    for _ in range(3):
        start(file, lcd_brightness="40")
    assert settings_in(file) == {"lcd-brightness": 90, "lcd-fit": "fit"}
    assert sum("older version" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize("text", ['{"lcd-brightness": 90}', '{"_x": 1, ', "[1]", ""])
def test_a_file_without_a_fingerprint_is_never_touched(file, text):
    file.parent.mkdir(parents=True)
    file.write_text(text)
    dump, asked = dumps(text_of(**{"lcd-brightness": "40"}))
    migrate_once(file, dump=dump)
    assert file.read_text() == text and asked == []


def test_dconf_unreadable_with_a_file_starts_normally(file):
    start(file, lcd_brightness="90")
    text = file.read_text()

    def dump(_path):
        raise MigrationError("no answer")

    migrate_once(file, dump=dump)
    assert file.read_text() == text


def test_dconf_emptied_afterwards_changes_nothing(file):
    # Cleaned up by hand; not even OmenRGB-Controller's older settings count then.
    start(file, lcd_brightness="90")
    text = file.read_text()
    dump, _ = dumps("", text_of(**{"lights-brightness": "5"}))
    migrate_once(file, dump=dump)
    assert file.read_text() == text


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_a_second_taking_over_that_cannot_be_saved_does_not_stop_the_hub(file):
    start(file, lcd_brightness="90")
    text = file.read_text()
    file.parent.chmod(0o500)
    try:
        start(file, lcd_brightness="40")
    finally:
        file.parent.chmod(0o700)
    assert file.read_text() == text
    start(file, lcd_brightness="40")
    assert settings_in(file) == {"lcd-brightness": 40}


# --- running dconf ---------------------------------------------------------------


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "dconf-user"
    path.write_bytes(b"GVariant" + bytes(16))
    return path


def failing(error):
    def run(*_args, **_kwargs):
        raise error

    return run


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("dconf"),
        subprocess.TimeoutExpired("dconf", 10),
        subprocess.CalledProcessError(1, "dconf", stderr="no such option"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
    ],
)
def test_a_failing_dconf_is_a_failed_migration(database, error):
    with pytest.raises(MigrationError):
        dconf_dump(NEW_PATH, database, run=failing(error))


def test_no_database_means_nothing_to_carry_over(tmp_path):
    # Also without the dconf program: a PC that never had GNOME settings.
    assert dconf_dump(NEW_PATH, tmp_path / "none", run=failing(FileNotFoundError())) == ""


def test_a_damaged_database_is_not_taken_for_an_empty_one(database):
    # `dconf dump` prints nothing at all then, and exits with 0.
    run = failing(AssertionError("not reached"))
    for content in (b"", b"garbage garbage"):
        database.write_bytes(content)
        with pytest.raises(MigrationError):
            dconf_dump(NEW_PATH, database, run=run)


@pytest.mark.skipif(shutil.which("dconf") is None, reason="dconf is not installed")
def test_the_real_dconf_program_on_a_made_up_database(tmp_path, monkeypatch, file):
    source, config = tmp_path / "source", tmp_path / "xdg"
    source.mkdir()
    (config / "dconf").mkdir(parents=True)
    (tmp_path / "run").mkdir(mode=0o700)
    lines = "".join(f"{key}={text}\n" for key, (text, _) in EVERY_KEY.items())
    (source / "keys").write_text(f"[{NEW_PATH.strip('/')}]\n{lines}", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")
    monkeypatch.delenv("DCONF_PROFILE", raising=False)
    monkeypatch.setenv("LC_ALL", "C")
    database = config / "dconf" / "user"
    subprocess.run(["dconf", "compile", str(database), str(source)], check=True)
    migrate_once(file, dump=lambda path: dconf_dump(path, database))
    settings = JsonSettings(file)
    assert settings.get("lcd-image") == EVERY_KEY["lcd-image"][1]
    assert settings.get("default-look") == LOOK
    assert set(settings_in(file)) == set(EVERY_KEY)


# --- the platform's start --------------------------------------------------------


@pytest.fixture
def started(monkeypatch, tmp_path, file):
    """gnome.main on fakes: no devices, no desktop, every file in tmp_path."""
    hubs = []

    class Hub(gnome.Hub):
        def __init__(self, settings, devices, **kwargs):
            super().__init__(settings, devices, **kwargs)
            hubs.append(self)

    class Runtime(ManualRuntime):
        def run_until_stopped(self):
            hubs[-1].brightness = hubs[-1].get("lcd-brightness")
            hubs[-1].report = json.loads((tmp_path / "status.json").read_text())

    theme = SimpleNamespace(wallpaper=lambda: None, on_change=lambda _callback: None)
    monkeypatch.setattr(gnome, "Hub", Hub)
    monkeypatch.setattr(gnome, "GLibRuntime", Runtime)
    monkeypatch.setattr(gnome, "HidrawBus", lambda: None)
    monkeypatch.setattr(gnome, "HelperRamBus", lambda: None)
    monkeypatch.setattr(gnome, "build_all", lambda _platform: [])
    monkeypatch.setattr(gnome.gnome_theme, "DesktopTheme", lambda: theme)
    monkeypatch.setattr(gnome.logind, "watch_for_sleep", lambda *_: None)
    monkeypatch.setattr(gnome, "default_settings_file", lambda: file)
    monkeypatch.setattr(gnome, "default_status_file", lambda: tmp_path / "status.json")
    monkeypatch.setattr(gnome, "default_focus_file", lambda: tmp_path / "run" / "focused-app")
    monkeypatch.setattr(gnome, "default_lcd_folder", lambda: tmp_path / "lcd")
    return hubs


def test_the_hub_starts_from_the_migrated_settings(started, monkeypatch, tmp_path, file):
    dump, _ = dumps(text_of(**{"lcd-brightness": "90"}))
    monkeypatch.setattr(gnome_migrate, "dconf_dump", dump)
    assert gnome.main([]) == 0
    assert started[0].brightness == 90
    assert started[0].report["devices"] == []  # running: there is a report
    assert json.loads((tmp_path / "status.json").read_text()) == {}  # and none afterwards


def test_a_start_after_a_kill_clears_the_old_report_and_hears_changes(
    started, monkeypatch, tmp_path, file
):
    """The set-up takes seconds. Meanwhile the page must not take the last run's report
    for this one's, and a setting changed by hand must count."""
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('{"lcd-brightness": 90}')
    status = tmp_path / "status.json"
    status.write_text('{"devices": [{"id": "OMEN-PC", "connected": true}]}')
    during = []

    def build(_platform):
        during.append(json.loads(status.read_text()))
        new = tmp_path / "new.json"
        new.write_text('{"lcd-brightness": 33}')
        new.replace(file)
        return []

    class Runtime(GLibRuntime):
        def run_until_stopped(self):
            self.every(20, lambda: started[-1].get("lcd-brightness") != 33 or self.stop())
            self.every(10000, lambda: self.stop() or False)
            super().run_until_stopped()
            started[-1].brightness = started[-1].get("lcd-brightness")

    monkeypatch.setattr(gnome, "build_all", build)
    monkeypatch.setattr(gnome, "GLibRuntime", Runtime)
    assert gnome.main([]) == 0
    assert during == [{}]
    assert started[0].brightness == 33


def test_a_request_that_could_not_be_cleared_is_cleared_five_seconds_later(
    started, monkeypatch, file
):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('{"lcd-brightness": 90, "default-action": "save"}')
    refused = refuse_the_clearing_write(monkeypatch, file)
    tries, save_pending = [], JsonSettings.save_pending
    seen = []

    class Runtime(ManualRuntime):
        def run_until_stopped(self):
            started[-1].brightness, started[-1].report = 0, {}
            seen.append(settings_in(file).get("default-action"))
            for interval, callback in list(self.timers.values()):
                if interval == 5000:
                    callback()
            seen.append(settings_in(file).get("default-action"))
            seen.append(len(tries))

    def counted(self):
        tries.append(1)
        save_pending(self)

    monkeypatch.setattr(JsonSettings, "save_pending", counted)
    monkeypatch.setattr(gnome, "GLibRuntime", Runtime)
    assert gnome.main([]) == 0
    assert len(refused) == 4
    assert seen == ["save", None, 1]  # tried once each time, not twice


def test_the_hub_does_not_start_while_old_settings_cannot_be_read(
    started, monkeypatch, caplog, file
):
    def dump(_path):
        raise MigrationError("no answer")

    monkeypatch.setattr(gnome_migrate, "dconf_dump", dump)
    assert gnome.main([]) == 1  # systemd and Konfusion then start it again
    assert started == [] and not file.exists()
    assert any("no answer" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("reported", [True, False])
def test_a_focus_report_that_is_already_there_counts(started, monkeypatch, tmp_path, reported):
    monkeypatch.setattr(gnome_migrate, "dconf_dump", dumps()[0])
    if reported:
        (tmp_path / "run").mkdir()
        (tmp_path / "run" / "focused-app").write_text("firefox.desktop\n")
    gnome.main([])
    assert started[0]._focus_report_wait_s == (None if reported else gnome.FOCUS_REPORT_WAIT_S)

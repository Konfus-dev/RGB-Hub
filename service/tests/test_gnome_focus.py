# SPDX-License-Identifier: GPL-3.0-or-later
"""The focused app, reported by the GNOME Shell extension in a small file."""

import os
import shutil
import stat

from gi.repository import Gio

from rgbhub.core.interfaces import ManualRuntime
from rgbhub.core.json_store import JsonSettings
from rgbhub.platforms.gnome import focus
from rgbhub.platforms.linux.glib_runtime import GLibRuntime


class Runtime(ManualRuntime):
    def watch_file(self, path, on_change):
        self.watched, self.changed = path, on_change
        return lambda: setattr(self, "watched", None)


def test_focus_file_read_at_start_and_on_change(tmp_path):
    path = tmp_path / "rgbhub" / "focused-app"
    path.parent.mkdir()
    path.write_text("firefox.desktop\n")  # the extension was there first
    runtime, settings = Runtime(), JsonSettings(tmp_path / "settings.json")
    stop = focus.watch(runtime, settings, path)
    assert settings.get("focused-app") == "firefox.desktop"
    assert runtime.watched == str(path)
    path.write_text("org.gnome.Terminal.desktop")
    runtime.changed()
    assert settings.get("focused-app") == "org.gnome.Terminal.desktop"
    path.write_text("")
    runtime.changed()
    assert settings.get("focused-app") == ""
    path.write_bytes(b"caf\xc3\xa9 \xff.desktop\nsecond line")  # never lets one stop us
    runtime.changed()
    assert settings.get("focused-app") == "café \ufffd.desktop"
    stop()
    assert runtime.watched is None


def test_focus_dir_created_private_and_missing_file_is_nothing(tmp_path):
    path = tmp_path / "rgbhub" / "focused-app"
    settings = JsonSettings(tmp_path / "settings.json")
    focus.watch(Runtime(), settings, path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert settings.get("focused-app") == "" and not path.exists()


def test_a_folder_that_cannot_be_made_does_not_stop_the_hub(tmp_path):
    (tmp_path / "rgbhub").write_text("a file where the folder belongs")
    settings = JsonSettings(tmp_path / "settings.json")
    focus.watch(Runtime(), settings, tmp_path / "rgbhub" / "focused-app")
    assert settings.get("focused-app") == ""


def test_reports_are_heard_again_after_the_folder_was_deleted(tmp_path):
    """With the real file watching, and written as the extension writes."""
    path = tmp_path / "rgbhub" / "focused-app"
    runtime, settings, seen = GLibRuntime(), JsonSettings(tmp_path / "settings.json"), []
    settings.subscribe(lambda _key: seen.append(settings.get("focused-app")))

    def report(app):
        os.makedirs(path.parent, 0o700, exist_ok=True)
        flags = Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION
        file = Gio.File.new_for_path(str(path))
        file.replace_contents(app.encode(), None, False, flags, None)

    stop = focus.watch(runtime, settings, path)
    steps = iter([lambda: report("a"), lambda: shutil.rmtree(path.parent), lambda: report("b")])
    runtime.every(300, lambda: (next(steps, lambda: None)(), "b" not in seen or runtime.stop())[1])
    runtime.every(15000, lambda: runtime.stop() or False)  # GLib looks again every few seconds
    runtime.run_until_stopped()
    stop()
    assert [app for app in seen if app] == ["a", "b"]

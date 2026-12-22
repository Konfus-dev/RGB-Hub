# SPDX-License-Identifier: GPL-3.0-or-later
"""The lock around settings.json, and what the JSON store does with it: two
programs write that file (the hub, and Konfusion for the settings page)."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from rgbhub.core import json_store
from rgbhub.core.filelock import LockTimeout, locked
from rgbhub.core.json_store import JsonSettings

SERVICE = Path(__file__).resolve().parents[1]

# Another program: takes the lock, says so, and does as told once it hears a line.
OTHER = """
import json, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from rgbhub.core.filelock import locked
path = Path(sys.argv[2])
with locked(path):
    print("held", flush=True)
    order = sys.stdin.readline().strip()
    if order == "write":
        data = json.loads(path.read_text())
        data["device-brightness"] = {"OMEN-PC": 40}
        path.write_text(json.dumps(data))
"""


@pytest.fixture
def other(tmp_path):
    """Starts that other program on a file; returns it once it holds the lock."""
    started = []

    def start(path):
        program = subprocess.Popen(
            [sys.executable, "-B", "-c", OTHER, str(SERVICE), str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(program)
        assert program.stdout.readline() == "held\n"
        return program

    yield start
    for program in started:
        program.kill()
        program.communicate()


def test_the_lock_is_a_file_beside_it_that_stays(tmp_path):
    path = tmp_path / "new" / "settings.json"  # the folder is made as needed
    with locked(path):
        assert [p.name for p in path.parent.iterdir()] == ["settings.json.lock"]
    assert (path.parent / "settings.json.lock").exists()


def test_a_held_lock_times_out_and_a_dead_holder_frees_it(tmp_path, other):
    path = tmp_path / "settings.json"
    holder = other(path)
    begun = time.monotonic()
    with pytest.raises(LockTimeout), locked(path, timeout=0.2):
        pass
    assert 0.2 <= time.monotonic() - begun < 1.5
    holder.kill()
    holder.wait()
    with locked(path, timeout=0.2):
        pass


def test_the_lock_is_freed_after_an_error(tmp_path):
    path = tmp_path / "settings.json"
    with pytest.raises(ZeroDivisionError), locked(path):
        raise ZeroDivisionError
    with locked(path, timeout=0):
        pass


def test_json_write_takes_lock_and_keeps_other_writers_keys(tmp_path, other):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store, seen = JsonSettings(path), []
    store.subscribe(seen.append)
    program = other(path)  # it is between its read and its write
    order = threading.Timer(0.3, lambda: program.communicate("write\n"))
    order.start()
    store.set("lcd-fit", "fit")  # waits for it, then reads what it wrote
    order.join()
    assert json.loads(path.read_text()) == {
        "lcd-brightness": 30,
        "device-brightness": {"OMEN-PC": 40},
        "lcd-fit": "fit",
    }
    assert seen == ["device-brightness", "lcd-fit"]


def test_lock_timeout_logs_and_skips_write_without_crash(tmp_path, other, monkeypatch, caplog):
    monkeypatch.setattr(json_store, "LOCK_WAIT_S", 0.2)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 30}))
    store = JsonSettings(path)
    holder = other(path)
    store.set("lcd-brightness", 60)
    assert json.loads(path.read_text()) == {"lcd-brightness": 30}
    assert store.get("lcd-brightness") == 60  # the lights still do as asked
    assert any("Could not save" in r.getMessage() for r in caplog.records)

    # A program that hangs with the lock costs one wait, not one per setting.
    begun = time.monotonic()
    for percent in range(20):
        store.set("lcd-brightness", percent)
    assert time.monotonic() - begun < 0.2

    holder.kill()
    holder.wait()
    store.set("lcd-brightness", 70)
    assert json.loads(path.read_text()) == {"lcd-brightness": 70}


def test_a_subscriber_may_set_another_setting(tmp_path):
    # The hub does this for "default-action"; the lock must be free by then.
    path = tmp_path / "settings.json"
    store = JsonSettings(path)
    store.subscribe(lambda key: key == "lcd-fit" and store.set("lcd-brightness", 10))
    begun = time.monotonic()
    store.set("lcd-fit", "fit")
    assert time.monotonic() - begun < 1
    assert json.loads(path.read_text()) == {"lcd-fit": "fit", "lcd-brightness": 10}


@pytest.fixture
def stuck(tmp_path, other, monkeypatch):
    """A store whose changes cannot be saved, and a function that frees the lock."""
    monkeypatch.setattr(json_store, "LOCK_WAIT_S", 0.05)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"default-action": "load", "lcd-brightness": 30}))
    store, holder = JsonSettings(path), other(path)

    def free():
        holder.kill()
        holder.wait()

    return path, store, free


def test_a_request_that_could_not_be_cleared_does_not_come_back(stuck):
    path, store, free = stuck
    store.set("default-action", "")
    seen = []
    store.subscribe(seen.append)
    # The owner makes a newer choice; the watch reports the file.
    path.write_text(json.dumps({"default-action": "load", "lcd-brightness": 55}))
    store.reload()
    assert seen == ["lcd-brightness"] and store.get("default-action") == ""
    free()
    store.save_pending()
    assert json.loads(path.read_text()) == {"lcd-brightness": 55}
    assert seen == ["lcd-brightness"]


def test_an_unsaved_change_is_saved_with_the_next_one(stuck):
    path, store, free = stuck
    store.set("lcd-brightness", 60)
    store.set("lcd-brightness", 61)  # the last one counts
    free()
    store.set("lcd-fit", "fit")
    data = json.loads(path.read_text())
    assert data == {"default-action": "load", "lcd-brightness": 61, "lcd-fit": "fit"}


def test_a_newer_value_in_the_file_wins_over_an_unsaved_one(stuck):
    path, store, free = stuck
    store.set("lcd-brightness", 60)
    path.write_text(json.dumps({"lcd-brightness": 45}))
    free()
    store.save_pending()
    assert store.get("lcd-brightness") == 45
    assert json.loads(path.read_text()) == {"lcd-brightness": 45}


def test_nothing_pending_means_no_work(tmp_path, monkeypatch):
    store = JsonSettings(tmp_path / "settings.json")
    monkeypatch.setattr(store, "_read", None)
    store.save_pending()
    assert list(tmp_path.iterdir()) == []

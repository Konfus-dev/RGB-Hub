# SPDX-License-Identifier: GPL-3.0-or-later
"""The Windows platform's main, session events and launcher (the parts that run on Linux)."""

import contextlib
import importlib.util
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from test_json_store import refuse_the_clearing_write

from rgbhub import __main__ as rgbhub_main
from rgbhub.core import constants
from rgbhub.core.hub import Hub
from rgbhub.core.interfaces import FakeHidBus, FakeRamBus, ManualRuntime
from rgbhub.core.json_store import JsonSettings
from rgbhub.core.thread_runtime import ThreadRuntime
from rgbhub.platforms import windows
from rgbhub.platforms.windows import focus, launcher, session

SERVICE = Path(__file__).resolve().parents[1]
REPO = SERVICE.parent


# --- detect / self-check ---------------------------------------------------------------


def test_detect_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert rgbhub_main.detect() == "windows"


def test_detect_linux_unchanged(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert rgbhub_main.detect() in ("gnome", "batocera")


def test_self_check_windows():
    """Imports every Windows module on Linux: no Win32 calls at import."""
    result = subprocess.run(
        [sys.executable, "-m", "rgbhub", "--self-check", "--platform", "windows"],
        cwd=SERVICE,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


# --- launcher --------------------------------------------------------------------------


def make_root(tmp_path, *versions, current=None):
    root = tmp_path / "RGB-Hub"
    for version in versions:
        (root / "versions" / version / "service").mkdir(parents=True)
        (root / "versions" / version / "site-packages").mkdir()
    if current:
        (root / "current.txt").write_text(current + "\n")
    return root


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_launcher_reads_current_and_restarts_on_75(tmp_path):
    root = make_root(tmp_path, "aaa", "bbb", current="aaa")
    commands = []

    def spawn(command):
        commands.append(command)
        if len(commands) == 1:
            (root / "current.txt").write_text("bbb")  # the updater activated a new version
            return launcher.EXIT_RESTART
        return launcher.EXIT_QUIT

    sleeps = []
    code = launcher.supervise(root, spawn, python="pythonw.exe", sleep=sleeps.append)
    assert code == 0
    assert len(commands) == 2
    first, second = commands
    assert str(root / "versions" / "aaa" / "service") in first
    assert str(root / "versions" / "aaa" / "site-packages") in first
    assert str(root / "versions" / "bbb" / "service") in second
    assert str(root / "versions" / "bbb" / "site-packages") in second
    assert first[0] == "pythonw.exe"
    assert first[-2:] == ["--platform", "windows"]
    assert sleeps == [launcher.RESTART_PAUSE_S]  # a short pause, no back-off


def test_launcher_backoff_on_crash(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    clock = FakeClock()
    codes = iter([1, 1, 1, 1, 1, 1, 1, 1, 0])
    sleeps = []

    def spawn(command):
        clock.now += 1  # crashes after a second
        return next(codes)

    code = launcher.supervise(root, spawn, python="py", sleep=sleeps.append, clock=clock)
    assert code == 0
    assert sleeps == [5, 10, 20, 40, 80, 160, 300, 300]


def test_launcher_backoff_resets_after_long_uptime(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    clock = FakeClock()
    runs = iter([(1, 1), (1, 1), (1, 1), (200, 1), (1, 1), (1, 0)])
    sleeps = []

    def spawn(command):
        uptime, code = next(runs)
        clock.now += uptime
        return code

    assert launcher.supervise(root, spawn, python="py", sleep=sleeps.append, clock=clock) == 0
    assert sleeps == [5, 10, 20, 5, 10]


def test_launcher_counts_quick_restart_requests(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    clock = FakeClock()
    codes = iter([75] * 7 + [0])
    sleeps = []

    def spawn(command):
        clock.now += 1
        return next(codes)

    assert launcher.supervise(root, spawn, python="py", sleep=sleeps.append, clock=clock) == 0
    # five quick restarts with the short pause, then it is treated as a crash loop
    assert sleeps == [2, 2, 2, 2, 2, 5, 10]


def test_launcher_restart_requests_after_long_runs_are_not_a_loop(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    clock = FakeClock()
    codes = iter([75] * 8 + [0])
    sleeps = []

    def spawn(command):
        clock.now += 3600  # an hour between updates
        return next(codes)

    assert launcher.supervise(root, spawn, python="py", sleep=sleeps.append, clock=clock) == 0
    assert sleeps == [2] * 8


def test_launcher_falls_back_to_the_last_version(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    commands = []

    def spawn(command):
        commands.append(command)
        if len(commands) == 1:
            (root / "current.txt").write_text("not-there")  # a broken update
            return launcher.EXIT_RESTART
        return launcher.EXIT_QUIT

    assert launcher.supervise(root, spawn, python="py", sleep=lambda s: None) == 0
    assert len(commands) == 2
    assert str(root / "versions" / "aaa" / "service") in commands[1]


def test_launcher_without_a_version_gives_up(tmp_path):
    root = make_root(tmp_path, "aaa")  # no current.txt
    spawned = []
    assert launcher.supervise(root, spawned.append, python="py", sleep=lambda s: None) == 1
    assert spawned == []


@pytest.mark.parametrize("text", ["", "..", "../aaa", "a/b", "a\\b", "missing"])
def test_launcher_refuses_odd_current(tmp_path, text):
    root = make_root(tmp_path, "aaa")
    (root / "current.txt").write_text(text)
    assert launcher.read_current(root) is None


def test_launcher_child_runs_the_hub_from_the_version(tmp_path):
    """The child command really puts the version's folders first and runs rgbhub."""
    root = tmp_path / "root"
    service = root / "versions" / "v1" / "service" / "rgbhub"
    service.mkdir(parents=True)
    (root / "versions" / "v1" / "site-packages").mkdir()
    (service / "__init__.py").write_text("")
    (service / "__main__.py").write_text(
        "import sys\ndef main(argv):\n    print('ran', argv)\n    return 75 if argv else 0\n"
    )
    command = launcher.child_command(
        sys.executable, launcher.version_paths(root, "v1"), ["--platform", "windows"]
    )
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 75, result.stderr
    assert "ran ['--platform', 'windows']" in result.stdout


def test_launcher_self_check_runs_the_named_version(tmp_path):
    root = make_root(tmp_path, "aaa", "bbb", current="aaa")
    commands = []

    def spawn(command):
        commands.append(command)
        return 0

    assert launcher.main(["--root", str(root), "--self-check", "bbb"], spawn=spawn) == 0
    (command,) = commands
    assert str(root / "versions" / "bbb" / "service") in command
    assert command[-3:] == ["--self-check", "--platform", "windows"]


def test_launcher_self_check_takes_the_version_folder_and_passes_its_exit_code(tmp_path):
    root = make_root(tmp_path, "aaa", "bbb", current="aaa")
    commands = []

    def spawn(command):
        commands.append(command)
        return 3

    folder = str(root / "versions" / "bbb")
    assert launcher.main(["--root", str(root), "--self-check", folder], spawn=spawn) == 3
    assert str(root / "versions" / "bbb" / "service") in commands[0]
    outside = tmp_path / "elsewhere" / "bbb"
    (outside / "service").mkdir(parents=True)
    argv = ["--root", str(root), "--self-check", str(outside)]
    assert launcher.main(argv, spawn=pytest.fail) == 1


@pytest.mark.parametrize("exit_code", [0, 75, 3, -15, 0xC0000005])
def test_launcher_once_passes_exit_code(tmp_path, exit_code):
    root = make_root(tmp_path, "aaa", current="aaa")
    commands = []

    def spawn(command):
        commands.append(command)
        return exit_code

    assert launcher.main(["--root", str(root), "--once"], spawn=spawn) == exit_code
    (command,) = commands  # once, whatever the code
    assert str(root / "versions" / "aaa" / "service") in command
    assert command[-2:] == ["--platform", "windows"]


def test_launcher_once_without_a_version_fails(tmp_path):
    root = make_root(tmp_path, "aaa")  # no current.txt
    assert launcher.main(["--root", str(root), "--once"], spawn=pytest.fail) == 1


def test_launcher_large_exit_codes_survive_sys_exit():
    """Windows' codes are unsigned 32-bit numbers; sys.exit takes signed ones
    there and would turn a crash's 0xC0000005 into another code."""
    assert launcher.for_sys_exit(0xC0000005) == 0xC0000005 - 2**32
    assert [launcher.for_sys_exit(n) for n in (0, 3, 75, -15)] == [0, 3, 75, -15]


def test_launcher_loop_mode_unchanged(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")

    def run(module):
        codes, commands, sleeps = iter([75, 1, 3, 75, 0]), [], []

        def spawn(command):
            commands.append(command)
            return next(codes)

        assert module.supervise(root, spawn, python="py", sleep=sleeps.append) == 0
        return commands, sleeps

    assert run(launcher) == run(load_old_launcher())

    codes = iter([0])
    assert launcher.main(["--root", str(root)], spawn=lambda command: next(codes)) == 0


def test_launcher_pythonw_beside_python(tmp_path):
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    assert launcher.windowless_python(str(tmp_path / "python.exe")) == str(tmp_path / "pythonw.exe")
    assert launcher.windowless_python("/usr/bin/python3") == "/usr/bin/python3"


def test_launcher_is_stdlib_only():
    source = Path(launcher.__file__).read_text()
    assert "from ." not in source and "import rgbhub" not in source
    assert "ctypes" not in source


# --- session events ----------------------------------------------------------------------


def make_session(runtime=None):
    calls = []
    watcher = session.SessionWatcher(
        runtime or ManualRuntime(),
        on_sleep=lambda: calls.append("sleep"),
        on_resume=lambda: calls.append("resume"),
        on_end=lambda: calls.append("end"),
    )
    return watcher, calls


def test_session_sleep_and_resume():
    watcher, calls = make_session()
    assert watcher.handle(session.WM_POWERBROADCAST, session.PBT_APMSUSPEND, 0) == 1
    assert watcher.handle(session.WM_POWERBROADCAST, session.PBT_APMRESUMEAUTOMATIC, 0) == 1
    assert watcher.handle(session.WM_POWERBROADCAST, 7, 0) == 1  # PBT_APMRESUMESUSPEND: ignored
    assert calls == ["sleep", "resume"]


def test_session_end():
    watcher, calls = make_session()
    assert watcher.handle(session.WM_QUERYENDSESSION, 0, 0) == 1  # never holds sign-out back
    assert watcher.handle(session.WM_ENDSESSION, 0, 0) == 0  # cancelled: nothing to do
    assert calls == []
    assert watcher.handle(session.WM_ENDSESSION, 1, 0) == 0
    assert calls == ["end"]


def test_session_other_messages_go_to_windows():
    watcher, _calls = make_session()
    assert watcher.handle(0x000F, 0, 0) is None  # WM_PAINT: DefWindowProc


def test_session_end_waits_for_the_loop():
    """on_end runs on the hub's loop, and the window waits until it is done."""
    runtime = ThreadRuntime()
    seen = []

    def on_end():
        seen.append(threading.current_thread().name)

    watcher = session.SessionWatcher(runtime, lambda: None, lambda: None, on_end)
    loop = threading.Thread(target=runtime.run_until_stopped, name="loop")
    loop.start()
    try:
        watcher.handle(session.WM_ENDSESSION, 1, 0)
        assert seen == ["loop"]
    finally:
        runtime.stop()
        loop.join(5)


def test_session_wait_is_bounded():
    class NeverRuns:
        def call_soon(self, fn):
            pass

    watcher = session.SessionWatcher(NeverRuns(), lambda: None, lambda: None, lambda: None)
    watcher.END_WAIT_S = 0.05
    watcher.handle(session.WM_ENDSESSION, 1, 0)  # returns, does not hang


def test_session_after_the_loop_closed():
    runtime = ThreadRuntime()
    runtime.stop()
    runtime.run_until_stopped()  # closes the loop
    watcher = session.SessionWatcher(runtime, lambda: None, lambda: None, lambda: None)
    assert watcher.handle(session.WM_ENDSESSION, 1, 0) == 0


def test_session_close_from_outside_means_quit():
    quits = []
    watcher = session.SessionWatcher(
        ManualRuntime(), lambda: None, lambda: None, lambda: None, on_quit=lambda: quits.append(1)
    )
    assert watcher.handle(session.WM_CLOSE, 0, 0) == 0  # the window stays; the hub quits
    assert quits == [1]


def test_session_end_during_a_quit_waits_for_the_hub_to_stop():
    """The loop has stopped (a Quit is unwinding): wait for `stopped`, not the loop."""
    runtime = ThreadRuntime()
    runtime.stop()
    runtime.run_until_stopped()  # closed: the end-of-session call cannot run
    stopped = threading.Event()
    ended = []
    watcher = session.SessionWatcher(
        runtime, lambda: None, lambda: None, lambda: ended.append(1), stopped=stopped
    )
    timer = threading.Timer(0.2, stopped.set)  # the hub finishes stopping a moment later
    timer.start()
    finished = threading.Event()
    thread = threading.Thread(
        target=lambda: (watcher.handle(session.WM_ENDSESSION, 1, 0), finished.set())
    )
    thread.start()
    assert not finished.wait(0.1)  # still waiting while the hub stops
    assert finished.wait(5)  # and released as soon as it has
    assert ended == []
    timer.join()


def test_session_end_wait_after_a_quit_is_bounded():
    runtime = ThreadRuntime()
    runtime.stop()
    runtime.run_until_stopped()
    watcher = session.SessionWatcher(
        runtime, lambda: None, lambda: None, lambda: None, stopped=threading.Event()
    )
    watcher.END_WAIT_S = 0.05
    assert watcher.handle(session.WM_ENDSESSION, 1, 0) == 0


def test_session_end_when_already_stopped_does_not_wait():
    class NeverRuns:
        def call_soon(self, fn):
            pass  # the loop is stopping: queued calls never run

    stopped = threading.Event()
    stopped.set()
    watcher = session.SessionWatcher(
        NeverRuns(), lambda: None, lambda: None, lambda: None, stopped=stopped
    )
    watcher.END_WAIT_S = 30  # would hang the test if it waited
    assert watcher.handle(session.WM_ENDSESSION, 1, 0) == 0


def test_session_start_off_windows_is_harmless():
    watcher, _calls = make_session()
    watcher.start()
    watcher.stop()


# --- platform main: places, settings, runtime file ------------------------------------------


def test_places_from_environment(tmp_path):
    places = windows.Places.from_environ(
        {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    )
    assert places.settings_file == tmp_path / "Roaming" / "rgbhub" / "settings.json"
    assert places.lcd_folder == tmp_path / "Roaming" / "rgbhub" / "lcd"
    assert places.data == tmp_path / "Local" / "rgbhub"
    assert places.runtime_file == tmp_path / "Local" / "rgbhub" / "runtime.json"
    assert places.status_file == tmp_path / "Local" / "rgbhub" / "status.json"
    assert places.log_file == tmp_path / "Local" / "rgbhub" / "hub.log"


def test_idle_picture_prefers_lcd_folder_then_wallpaper_then_logo(tmp_path):
    folder = tmp_path / "lcd"
    wallpaper_file = tmp_path / "wall.png"
    Image.new("RGB", (100, 60), "red").save(wallpaper_file)

    # nothing in the folder, a wallpaper: the wallpaper
    picture = windows.idle_picture(folder, wallpaper=lambda: wallpaper_file)
    assert picture.size == (100, 60) and picture.getpixel((0, 0))[:3] == (255, 0, 0)

    # no wallpaper either: the Windows logo
    picture = windows.idle_picture(folder, wallpaper=lambda: None)
    assert picture.size == (480, 480)

    # an unreadable wallpaper: the logo, no exception
    broken = tmp_path / "broken.png"
    broken.write_text("not a picture")
    assert windows.idle_picture(folder, wallpaper=lambda: broken).size == (480, 480)

    # a picture in the folder wins
    folder.mkdir()
    Image.new("RGB", (50, 50), "blue").save(folder / "mine.png")
    picture = windows.idle_picture(folder, wallpaper=lambda: wallpaper_file)
    assert picture.getpixel((0, 0))[:3] == (0, 0, 255)


def test_wallpaper_watch_calls_on_change_only_when_it_changes():
    signatures = iter(["a", "a", "b", "b", "a"])
    changes = []
    poll = windows.change_watch(lambda: next(signatures), lambda: changes.append(1))
    for _ in range(4):
        assert poll() is True
    assert changes == [1, 1]


# --- VM guard ---------------------------------------------------------------------------


class FakeRun:
    def __init__(self, stdout="", error=None):
        self.stdout, self.error, self.commands = stdout, error, []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(command, 0, self.stdout, "")


@pytest.mark.parametrize(
    "stdout, inside",
    [
        ("QEMU\nStandard PC (Q35 + ICH9, 2009)\n", True),
        ("Microsoft Corporation\nVirtual Machine\n", True),
        ("VMware, Inc.\nVMware Virtual Platform\n", True),
        ("HP\nOMEN 45L Gaming Desktop GT22-1xxx\n", False),
        ("", False),
    ],
)
def test_in_virtual_machine(stdout, inside):
    run = FakeRun(stdout)
    assert windows.in_virtual_machine(run=run) is inside
    assert "Win32_ComputerSystem" in " ".join(run.commands[0])


def test_in_virtual_machine_when_powershell_fails():
    assert windows.in_virtual_machine(run=FakeRun(error=OSError("no powershell"))) is False
    error = subprocess.TimeoutExpired("powershell", 30)
    assert windows.in_virtual_machine(run=FakeRun(error=error)) is False


def test_in_virtual_machine_off_windows_asks_nothing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert windows.in_virtual_machine() is False


def test_main_does_nothing_in_a_virtual_machine(monkeypatch, tmp_path):
    monkeypatch.setattr(windows, "in_virtual_machine", lambda: True)
    monkeypatch.setattr(windows, "run", lambda *a, **k: pytest.fail("started in a VM"))
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        assert windows.main([]) == 0
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
    assert "virtual machine" in (tmp_path / "Local" / "rgbhub" / "hub.log").read_text()


# --- the whole platform on fakes ----------------------------------------------------------


class FakeSession:
    instances = []

    def __init__(self, runtime, on_sleep, on_resume, on_end, on_quit=None, stopped=None):
        self.runtime = runtime
        self.on_sleep, self.on_resume, self.on_end = on_sleep, on_resume, on_end
        self.on_quit, self.hub_stopped = on_quit, stopped
        self.started = self.stopped = False
        FakeSession.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class RecordingDevice:
    """A device that notes what the hub asks of it."""

    id = "OMEN-PC"
    label = "Recording"

    def __init__(self):
        self.calls = []

    def attach(self, hub):
        self.hub = hub

    def status(self):
        return {"connected": True}

    def __getattr__(self, name):  # start, stop, show_default, on_changed, ...
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args: self.calls.append(name)


def places_in(tmp_path):
    return windows.Places.from_environ(
        {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    )


def fakes():
    return {
        "hid_bus": FakeHidBus({}),
        "ram_bus": FakeRamBus([]),
        "runtime": ThreadRuntime(poll_s=0.05),
        "session_factory": FakeSession,
    }


SESSION_S = 10  # how long run() may take to start its session


def wait_for(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.05)


def close_from_outside(s, _places):
    s.runtime.call_soon(s.on_quit)  # WM_CLOSE from taskkill, via SessionWatcher


def run_platform(tmp_path, monkeypatch, act=close_from_outside, **extra):
    """Run windows.run() on fakes; `act(session, places)` runs on another thread.
    Returns (exit code, places, the recording device)."""
    FakeSession.instances.clear()
    device = RecordingDevice()
    monkeypatch.setattr(windows, "build_all", lambda platform: [device])
    places = places_in(tmp_path)

    args = {**fakes(), **extra}
    failed = []

    def drive():
        try:
            wait_for(lambda: FakeSession.instances and FakeSession.instances[0].started, SESSION_S)
            act(FakeSession.instances[0], places)
            with contextlib.suppress(RuntimeError):  # it has stopped
                close_from_outside(FakeSession.instances[0], places)
        except BaseException as error:  # pytest.fail's too
            failed.append(error)
        finally:  # whatever failed must not leave the hub running
            args["runtime"].stop()

    driver = threading.Thread(target=drive, daemon=True)
    driver.start()
    code = windows.run(places, **args)
    driver.join(SESSION_S + 5)
    if failed:
        raise failed[0]
    return code, places, device


def assert_stopped_once_with_default(device, places):
    assert device.calls.count("show_default") == 1
    assert device.calls.count("stop") == 1
    assert device.calls.index("show_default") < device.calls.index("stop")
    assert FakeSession.instances[0].hub_stopped.is_set()
    assert not places.runtime_file.exists()  # removed on the way out
    assert json.loads(places.status_file.read_text()) == {}


def test_run_has_no_tray_window_or_server(tmp_path, monkeypatch):
    code = (
        "import sys; sys.modules['pystray'] = None; sys.modules['hid'] = None;"
        "import rgbhub.platforms.windows, rgbhub.platforms.windows.session,"
        " rgbhub.platforms.windows.launcher;"
        "assert not {'webbrowser', 'http.server'} & set(sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=SERVICE, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr

    def no_server(*_args, **_kw):
        raise AssertionError("a port was opened")

    monkeypatch.setattr(socket.socket, "bind", no_server)
    monkeypatch.setattr(subprocess, "Popen", no_server)
    code, places, device = run_platform(tmp_path, monkeypatch)
    assert code == 0
    assert FakeSession.instances[0].stopped
    assert_stopped_once_with_default(device, places)


def old_updater_accepts(info) -> bool:
    """The check in WindowsLayout._hub() up to 847df54, word for word."""
    return (
        isinstance(info, dict)
        and type(info.get("pid")) is int
        and type(info.get("port")) is int
        and isinstance(info.get("token"), str)
        and type(info.get("started")) in (int, float)
    )


def test_runtime_file_has_pid_and_started_only(tmp_path):
    """Only those two mean anything; the other two are placeholders."""
    path = tmp_path / "Local" / "rgbhub" / "runtime.json"
    windows.write_runtime_file(path, pid=42, now=lambda: 12.5)
    info = json.loads(path.read_text())
    assert info == {"pid": 42, "started": 12.5, "port": 0, "token": ""}
    assert list(path.parent.iterdir()) == [path]  # no temporary file left


def test_running_hubs_runtime_file_is_accepted_by_the_old_updater(tmp_path, monkeypatch):
    """Else it takes the new version for one that did not start, and goes back."""
    seen = {}

    def act(s, places):
        seen.update(json.loads(places.runtime_file.read_text()))
        close_from_outside(s, places)

    run_platform(tmp_path, monkeypatch, act)
    assert seen["pid"] == os.getpid()
    assert old_updater_accepts(seen)
    assert not old_updater_accepts({"pid": 1, "started": 1.0})


def test_status_file_attached_on_windows(tmp_path, monkeypatch):
    seen = {}

    def act(s, places):
        for _ in range(200):
            if places.status_file.exists():
                break
            time.sleep(0.02)
        seen.update(json.loads(places.status_file.read_text()))
        close_from_outside(s, places)

    _code, places, _device = run_platform(tmp_path, monkeypatch, act)
    assert [d["id"] for d in seen["devices"]] == ["OMEN-PC"]
    assert json.loads(places.status_file.read_text()) == {}


def test_a_start_after_a_kill_clears_the_old_report_and_hears_changes(tmp_path, monkeypatch):
    places = places_in(tmp_path)
    for path in (places.settings_file, places.status_file):
        path.parent.mkdir(parents=True, exist_ok=True)
    places.settings_file.write_text('{"lcd-brightness": 90}')
    places.status_file.write_text('{"devices": [{"id": "OMEN-PC", "connected": true}]}')
    during, make, devices = [], windows.Platform, []

    def slow_set_up(*args, **kwargs):
        during.append(json.loads(places.status_file.read_text()))
        new = tmp_path / "new.json"
        new.write_text('{"lcd-brightness": 33}')
        new.replace(places.settings_file)
        return make(*args, **kwargs)

    class Device(RecordingDevice):
        def attach(self, hub):
            super().attach(hub)
            devices.append(self)

    def act(_session, _places):
        wait_for(lambda: devices[0].hub.get("lcd-brightness") == 33, 10)

    monkeypatch.setattr(windows, "Platform", slow_set_up)
    monkeypatch.setitem(globals(), "RecordingDevice", Device)
    run_platform(tmp_path, monkeypatch, act)
    assert during == [{}]


def test_a_request_that_could_not_be_cleared_is_cleared_at_the_next_tick(tmp_path, monkeypatch):
    """Konfusion's page keeps everything locked until then."""
    file = places_in(tmp_path).settings_file
    file.parent.mkdir(parents=True)
    file.write_text('{"lcd-brightness": 90}')
    monkeypatch.setattr(constants, "RECONNECT_INTERVAL_S", 0.2)
    refused = refuse_the_clearing_write(monkeypatch, file)

    def act(_session, _places):
        new = tmp_path / "new.json"
        # Nothing else to write: a change of the file would be read, and so saved, at once.
        new.write_text('{"lcd-brightness": 90, "default-action": "load"}')
        new.rename(file)
        wait_for(lambda: len(refused) == 4, 10)
        wait_for(lambda: "default-action" not in json.loads(file.read_text()), 5)

    run_platform(tmp_path, monkeypatch, act)


def test_auto_mode_leaves_the_normal_look_while_konfusion_is_in_front(tmp_path, monkeypatch):
    places = places_in(tmp_path)
    places.settings_file.parent.mkdir(parents=True)
    places.settings_file.write_text('{"auto-devices": {"OMEN-PC": true}}')
    doom = focus.Foreground(r"C:\Games\Doom.exe", None, 100, "DOOM")
    window = focus.Foreground(r"C:\Python\pythonw.exe", None, 900, "Konfusion")
    page = focus.Foreground(r"C:\Edge\msedge.exe", None, 901, "Konfusion - GitHub")
    current, hubs = [doom], []
    monkeypatch.setattr(focus, "foreground_app", lambda: current[0])
    monkeypatch.setattr(windows, "Hub", lambda *a, **kw: hubs.append(Hub(*a, **kw)) or hubs[-1])

    def act(_session, _places):
        for app, normal in ((doom, False), (window, True), (doom, False), (page, False)):
            current[0] = app
            wait_for(lambda: (hubs[0].look is None) == normal, 10)  # noqa: B023
            if not normal:
                wait_for(lambda: hubs[0].get("focused-app") == app.exe.lower(), 10)  # noqa: B023
                assert hubs[0].look is not None

    run_platform(tmp_path, monkeypatch, act)


def test_run_ends_with_the_session(tmp_path, monkeypatch):
    """Windows ends the process as soon as the hub says it has stopped, so the
    files must be right by then."""
    left = {}

    def act(s, places):
        original = s.hub_stopped.set

        def stopped():
            left["runtime"] = places.runtime_file.exists()
            left["status"] = json.loads(places.status_file.read_text())
            original()

        s.hub_stopped.set = stopped
        s.runtime.call_soon(s.on_end)  # what SessionWatcher does: on the loop

    code, places, device = run_platform(tmp_path, monkeypatch, act)
    assert code == 0
    assert left == {"runtime": False, "status": {}}
    assert_stopped_once_with_default(device, places)


def test_run_gives_way_to_a_hub_already_running(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "_sleep", lambda s: pytest.fail("waited"))
    monkeypatch.setattr(windows, "build_all", lambda platform: pytest.fail("built devices"))
    places = places_in(tmp_path)
    places.data.mkdir(parents=True)
    places.runtime_file.write_text("the other hub's")
    places.status_file.write_text("the other hub's")
    told = konfusion_client(tmp_path)
    monkeypatch.setenv("KONFUSION_TOOL", "rgbhub")
    args = {**fakes(), "session_factory": lambda *a, **k: pytest.fail("session")}
    assert windows.run(places, **args, single_instance=lambda: False) == 0
    assert places.runtime_file.read_text() == places.status_file.read_text() == "the other hub's"
    ((kind, text),) = told()
    assert kind == "problem" and "already running" in text  # Konfusion's own copy cannot run

    # Started by hand: Konfusion's copy may be the one that runs. Nothing to report.
    monkeypatch.delenv("KONFUSION_TOOL")
    assert windows.run(places, **args, single_instance=lambda: False) == 0
    assert len(told()) == 1


@pytest.fixture
def no_wait(monkeypatch):
    """Time for the wait for the mutex: passes only while it sleeps."""
    now = [0.0]
    monkeypatch.setattr(windows, "_clock", lambda: now[0])
    monkeypatch.setattr(windows, "_sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


def test_run_once_waits_for_the_hub_before_it(tmp_path, monkeypatch, no_wait):
    """Konfusion ended the launcher and starts it again; our own hub is still stopping."""
    monkeypatch.setenv("KONFUSION_TOOL", "rgbhub")
    monkeypatch.setenv(launcher.STOP_WITH_STDIN, "1")
    monkeypatch.setattr(windows, "when_launcher_ends", lambda stop: None)
    told = konfusion_client(tmp_path)
    code, *_rest = run_platform(tmp_path, monkeypatch, single_instance=lambda: no_wait[0] >= 6)
    assert code == 0 and 6 <= no_wait[0] < 7
    assert [kind for kind, _text in told()] == ["ok"]


def test_run_once_gives_way_after_a_while(tmp_path, monkeypatch, no_wait):
    monkeypatch.setattr(windows, "build_all", lambda platform: pytest.fail("built devices"))
    monkeypatch.setenv("KONFUSION_TOOL", "rgbhub")
    monkeypatch.setenv(launcher.STOP_WITH_STDIN, "1")
    told = konfusion_client(tmp_path)
    assert windows.run(places_in(tmp_path), **fakes(), single_instance=lambda: False) == 0
    assert 15 <= no_wait[0] < 16
    ((_kind, text),) = told()
    assert "already running" in text and "outside" not in text


def test_run_when_it_is_the_only_hub(tmp_path, monkeypatch):
    claims = []

    def claim():
        claims.append(1)
        return True

    code, *_rest = run_platform(tmp_path, monkeypatch, single_instance=claim)
    assert code == 0 and claims == [1]


# --- what Konfusion is told ------------------------------------------------------------------

CLIENT = """
import json, pathlib
def _say(kind, *args, tool=None):
    assert tool == "rgbhub"
    with open(pathlib.Path(__file__).with_name("said"), "a") as file:
        file.write(json.dumps([kind, *args]) + "\\n")
def ok(text, tool=None): _say("ok", text, tool=tool)
def problem(text, tool=None): _say("problem", text, tool=tool)
def notify(title, body="", tool=None): _say("notify", title, body, tool=tool)
"""


def konfusion_client(tmp_path, code=CLIENT):
    """Install a fake Konfusion; returns a function giving what it was told."""
    folder = tmp_path / "Local" / "Konfusion-app" / "hub"
    folder.mkdir(parents=True)
    (folder / "konfusion_client.py").write_text(code)
    said = folder / "said"
    return lambda: [json.loads(x) for x in said.read_text().splitlines()] if said.exists() else []


def test_run_tells_konfusion_once_that_the_lights_run(tmp_path, monkeypatch):
    told = konfusion_client(tmp_path)
    run_platform(tmp_path, monkeypatch)
    assert told() == [["ok", "Lights running"]]


@pytest.mark.parametrize("code", ["", "syntax error(", "raise SystemExit(3)", "def ok(): pass"])
def test_run_with_a_broken_or_old_konfusion_client(tmp_path, monkeypatch, code):
    konfusion_client(tmp_path, code)
    assert run_platform(tmp_path, monkeypatch)[0] == 0


@pytest.fixture
def main_env(tmp_path):
    """main() with its folders under tmp_path, and the log handlers removed afterwards."""
    root = logging.getLogger()
    before = list(root.handlers)
    yield places_in(tmp_path)
    for handler in root.handlers[:]:
        if handler not in before:
            root.removeHandler(handler)
            handler.close()


def test_main_reports_an_error_to_the_log_and_konfusion(tmp_path, monkeypatch, main_env):
    told = konfusion_client(tmp_path)
    monkeypatch.setattr(windows, "in_virtual_machine", lambda: False)

    def broken(places):
        raise OSError("no such thing")

    monkeypatch.setattr(windows, "run", broken)
    monkeypatch.setattr(sys, "stdout", None)  # as under pythonw.exe
    monkeypatch.setattr(sys, "stderr", None)
    assert windows.main([]) == 1
    assert "no such thing" in main_env.log_file.read_text()
    ((kind, text),) = told()
    assert kind == "problem" and "no such thing" in text


def test_run_logs_how_to_approve_an_update_that_waits(tmp_path, monkeypatch, caplog):
    """The updater of a tray version recorded it; the menu that offered it is gone."""
    sha = "e" * 40
    places = places_in(tmp_path)
    root = tmp_path / "Local" / "Programs" / "RGB-Hub"
    root.mkdir(parents=True)
    places.data.mkdir(parents=True)
    (root / "current.txt").write_text(sha + "\n")
    pending = places.data / "pending-privileged.json"
    pending.write_text(json.dumps({"version": sha, "changes": ["helper/x.py"]}))
    with caplog.at_level(logging.WARNING):
        run_platform(tmp_path, monkeypatch)
    assert "approve-privileged.ps1" in caplog.text and str(root / "versions" / sha) in caplog.text
    caplog.clear()

    (root / "current.txt").write_text("a" * 40)  # gone back: not that version's any more
    with caplog.at_level(logging.WARNING):
        run_platform(tmp_path, monkeypatch)
    assert "approve-privileged" not in caplog.text


# --- a real start: launcher and hub as processes, with fakes for the devices ----------------


OLD_LAUNCHER = Path(__file__).with_name("data") / "launcher_847df54.py"


def load_old_launcher():
    """<root>\\launcher.py as it is on PCs that had the tray version: an update does
    not replace it. The file is a verbatim copy."""
    spec = importlib.util.spec_from_file_location("old_launcher", OLD_LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """(root, version, places): this code installed as a version, in temporary
    folders, with an empty stand-in for the USB library."""
    version = "c" * 40
    root = tmp_path / "Local" / "Programs" / "RGB-Hub"
    folder = root / "versions" / version
    skip = shutil.ignore_patterns("__pycache__")
    shutil.copytree(SERVICE / "rgbhub", folder / "service" / "rgbhub", ignore=skip)
    (folder / "site-packages").mkdir()
    (folder / "site-packages" / "hid.py").write_text("def enumerate(*args): return []\n")
    (root / "current.txt").write_text(version + "\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return root, version, places_in(tmp_path)


@contextlib.contextmanager
def launched(*command):
    """A process of its own, with a time limit on whatever waits for it. It and
    all it started (the stub hub) are gone afterwards, however the test ends."""
    process = subprocess.Popen(
        [sys.executable, *map(str, command)],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError):  # none is left
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(5)


# Runs the old launcher's loop until it would start the hub a second time.
UNTIL_SECOND_START = """
import pathlib, runpy, sys
old = runpy.run_path(sys.argv[1])
def sleep(seconds): sys.exit(42)
old["supervise"](pathlib.Path(sys.argv[2]), old["run_child"], python=sys.executable, sleep=sleep)
"""


def test_new_version_checks_and_starts_under_the_old_launcher(installed):
    root, version, places = installed
    with launched(OLD_LAUNCHER, "--root", root, "--self-check", version) as check:
        assert check.wait(60) == 0  # asked before activating

    with launched("-c", UNTIL_SECOND_START, OLD_LAUNCHER, root) as process:
        wait_for(places.runtime_file.exists)
        wait_for(lambda: "RGB-Hub running" in places.log_file.read_text())
        time.sleep(1)  # an unread or closed stdin must not stop it
        info = json.loads(places.runtime_file.read_text())
        assert process.poll() is None
        os.kill(info["pid"], signal.SIGKILL)
        assert process.wait(30) == 42  # it ran until it was ended, then would be started again
    assert old_updater_accepts(info)


def test_launcher_once_takes_the_hub_with_it(installed):
    """Konfusion ends only the process it started. A hub left behind would keep
    the next one from starting."""
    root, _version, places = installed
    with launched(launcher.__file__, "--root", root, "--once") as process:
        wait_for(places.runtime_file.exists)
        pid = json.loads(places.runtime_file.read_text())["pid"]
        time.sleep(1)
        assert process.poll() is None and places.runtime_file.exists()  # it stays
        process.kill()
        process.wait(5)
        wait_for(lambda: not places.runtime_file.exists())
        assert json.loads(places.status_file.read_text()) == {}  # it stopped properly
        wait_for(lambda: not Path(f"/proc/{pid}").exists())


# --- one hub at a time, missed sleeps ------------------------------------------------------


def test_claim_single_instance(monkeypatch):
    monkeypatch.setattr(windows, "_instance", None)
    names = []

    def first(name):
        names.append(name)
        return 1234, 0

    assert windows.claim_single_instance(first) is True
    assert names == ["Local\\RGBHub"]
    assert windows._instance == 1234  # kept for the life of the process
    assert windows.claim_single_instance(lambda name: (99, 183)) is False  # ERROR_ALREADY_EXISTS


def test_claim_single_instance_when_it_cannot_tell(monkeypatch):
    monkeypatch.setattr(windows, "_instance", None)
    assert windows.claim_single_instance(lambda name: (None, 5)) is True

    def broken(name):
        raise OSError("no kernel32")

    assert windows.claim_single_instance(broken) is True
    monkeypatch.setattr(sys, "platform", "linux")
    assert windows.claim_single_instance() is True


def test_suspended_seconds_from_the_two_clocks():
    # 1000 s since boot by the tick count; 940 s of it awake: slept 60 s
    assert windows.suspended_seconds(lambda: (1_000_000, 9_400_000_000)) == pytest.approx(60.0)
    assert windows.suspended_seconds(lambda: (5_000, 50_000_000)) == 0.0
    # the tick count's coarser steps may put it a little behind: never negative
    assert windows.suspended_seconds(lambda: (4_990, 50_000_000)) == 0.0


def test_suspended_seconds_when_the_clocks_cannot_be_read(monkeypatch):
    def broken():
        raise OSError("no kernel32")

    assert windows.suspended_seconds(broken) == 0.0
    monkeypatch.setattr(sys, "platform", "linux")
    assert windows.suspended_seconds() == 0.0


def test_hub_notices_an_unannounced_sleep_with_the_windows_clocks(tmp_path):
    """The hub's backstop, fed by the Windows clocks: a jump means it slept."""
    from rgbhub.core.hub import Hub

    clocks = [(1_000_000, 10_000_000_000)]  # awake all along
    device = RecordingDevice()
    hub = Hub(
        JsonSettings(tmp_path / "settings.json"),
        [device],
        slept=lambda: windows.suspended_seconds(lambda: clocks[0]),
    )
    hub.tick_slow()
    assert "on_resume" not in device.calls
    clocks[0] = (1_600_000, 10_100_000_000)  # 600 s on, only 10 s of them awake
    hub.tick_slow()
    assert "on_resume" in device.calls


def test_launcher_self_check_refuses_odd_versions(tmp_path):
    root = make_root(tmp_path, "aaa", current="aaa")
    for name in ("..", "missing", "../aaa"):
        assert launcher.main(["--root", str(root), "--self-check", name], spawn=pytest.fail) == 1

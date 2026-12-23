# SPDX-License-Identifier: GPL-3.0-or-later
"""Installing on Windows from Ubuntu, and Windows' update layout.

Nothing here touches Windows or the real system: the Windows partition, the
install folders and the hub's runtime.json are temporary folders, programs
and HTTP requests go to fakes."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from rgbhub.core.settings_schema import DEFAULTS
from rgbhub.updater import RestartPutOff, UpdateError
from rgbhub.updater import install as install_mod
from rgbhub.updater.layouts import windows as win_layout
from rgbhub.updater.layouts.windows import WindowsLayout, unpack_wheels, windows_requirements
from rgbhub.updater.store import Store

A = "a" * 40
B = "b" * 40
REPO = Path(__file__).resolve().parents[2]
UPDATER_DIR = REPO / "service" / "rgbhub" / "updater"
INSTALL = REPO / "install"
PYPROJECT = (REPO / "service" / "pyproject.toml").read_text()


def load_settings_module():
    spec = importlib.util.spec_from_file_location(
        "windows_settings", INSTALL / "windows_settings.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ws = load_settings_module()


# ---- settings from Ubuntu ------------------------------------------------------


def convert(values, tmp_path, **kw):
    kw.setdefault("windows_mount", tmp_path / "mnt")
    return ws.convert(values, "jercl", **kw)


def test_settings_conversion_keeps_only_non_defaults(tmp_path):
    values = {key: value for key, value in DEFAULTS.items()}
    values["lcd-brightness"] = 55
    values["zone-colours"] = {"HP Omen 30L/Omen Logo": "#DC8ADD"}
    values["auto-lcd"] = True  # the default
    values["status"] = '{"busy": true}'  # the hub's, never copied
    values["focused-app"] = "firefox"
    values["default-action"] = "save"
    values["device-speeds"] = {"RAM": "fast"}  # wrong kind: dropped
    values["no-such-key"] = 1
    settings, copies = convert(values, tmp_path)
    assert settings == {"lcd-brightness": 55, "zone-colours": {"HP Omen 30L/Omen Logo": "#DC8ADD"}}
    assert copies == []


def test_settings_conversion_rewrites_and_copies_pictures(tmp_path):
    pics = tmp_path / "home" / "Pictures"
    pics.mkdir(parents=True)
    (pics / "cat.png").write_bytes(b"cat")
    (pics / "dog.jpg").write_bytes(b"dog")
    other = tmp_path / "home" / "Downloads"
    other.mkdir()
    (other / "cat.png").write_bytes(b"another cat")  # same name, different picture
    on_windows = tmp_path / "mnt" / "Users" / "jercl" / "OneDrive" / "Pictures"
    on_windows.mkdir(parents=True)
    (on_windows / "spike.jpg").write_bytes(b"spike")
    look = {"lcd-image": str(pics / "dog.jpg"), "lcd-brightness": 90}
    values = {
        "lcd-image": str(pics / "cat.png"),
        "auto-idle-image": str(on_windows / "spike.jpg"),
        "lcd-recent-images": [
            str(pics / "cat.png"),
            str(other / "cat.png"),
            str(tmp_path / "gone.png"),  # missing: left out
            str(on_windows / "spike.jpg"),
        ],
        "default-look": json.dumps(look),
    }
    settings, copies = convert(values, tmp_path)
    folder = "C:\\Users\\jercl\\AppData\\Roaming\\rgbhub\\pictures\\"
    assert settings["lcd-image"] == folder + "cat.png"
    # A picture already on the Windows partition is used where it is.
    assert settings["auto-idle-image"] == "C:\\Users\\jercl\\OneDrive\\Pictures\\spike.jpg"
    assert settings["lcd-recent-images"] == [
        folder + "cat.png",
        folder + "cat-2.png",
        "C:\\Users\\jercl\\OneDrive\\Pictures\\spike.jpg",
    ]
    assert json.loads(settings["default-look"]) == {
        "lcd-image": folder + "dog.jpg",
        "lcd-brightness": 90,
    }
    assert sorted(copies) == sorted(
        [
            (pics / "cat.png", "cat.png"),
            (other / "cat.png", "cat-2.png"),
            (pics / "dog.jpg", "dog.jpg"),
        ]
    )

    # A missing picture setting falls back to the default (and is then left out).
    settings, _ = convert({"lcd-image": str(tmp_path / "gone.png")}, tmp_path)
    assert settings == {}


def seed(tmp_path, values):
    home = tmp_path / "mnt" / "Users" / "jercl"
    home.mkdir(parents=True, exist_ok=True)
    return ws.seed(
        values,
        windows_home=home,
        windows_user="jercl",
        windows_mount=tmp_path / "mnt",
        ubuntu_config=tmp_path / "home" / ".config" / "rgbhub",
    ), home / "AppData" / "Roaming" / "rgbhub"


def test_settings_seed_writes_settings_pictures_and_lcd_folder(tmp_path):
    pics = tmp_path / "home" / "Pictures"
    pics.mkdir(parents=True)
    (pics / "cat.png").write_bytes(b"cat")
    lcd = tmp_path / "home" / ".config" / "rgbhub" / "lcd"
    lcd.mkdir(parents=True)
    (lcd / "a.png").write_bytes(b"lcd")
    _, roaming = seed(tmp_path, {"lcd-image": str(pics / "cat.png"), "lcd-brightness": 40})
    saved = json.loads((roaming / "settings.json").read_text())
    assert saved == {
        "lcd-brightness": 40,
        "lcd-image": "C:\\Users\\jercl\\AppData\\Roaming\\rgbhub\\pictures\\cat.png",
    }
    assert (roaming / "pictures" / "cat.png").read_bytes() == b"cat"
    assert (roaming / "lcd" / "a.png").read_bytes() == b"lcd"


def test_settings_never_overwritten(tmp_path):
    pics = tmp_path / "home" / "Pictures"
    pics.mkdir(parents=True)
    (pics / "cat.png").write_bytes(b"new cat")
    lcd = tmp_path / "home" / ".config" / "rgbhub" / "lcd"
    lcd.mkdir(parents=True)
    (lcd / "a.png").write_bytes(b"new lcd")
    roaming = tmp_path / "mnt" / "Users" / "jercl" / "AppData" / "Roaming" / "rgbhub"
    (roaming / "lcd").mkdir(parents=True)
    (roaming / "lcd" / "mine.png").write_bytes(b"windows lcd")
    (roaming / "settings.json").write_text('{"lcd-brightness": 10}\n')
    messages, _ = seed(tmp_path, {"lcd-image": str(pics / "cat.png"), "lcd-brightness": 40})
    assert (roaming / "settings.json").read_text() == '{"lcd-brightness": 10}\n'
    assert not (roaming / "pictures").exists()
    assert sorted(p.name for p in (roaming / "lcd").iterdir()) == ["mine.png"]
    assert any("kept" in m for m in messages)

    # Pictures already on Windows are never replaced either.
    (roaming / "settings.json").unlink()
    (roaming / "pictures").mkdir()
    (roaming / "pictures" / "cat.png").write_bytes(b"windows cat")
    seed(tmp_path, {"lcd-image": str(pics / "cat.png")})
    assert (roaming / "pictures" / "cat.png").read_bytes() == b"windows cat"


@pytest.fixture
def no_settings_file(tmp_path, monkeypatch):
    """`dump` for a missing settings.json, with this dconf output instead."""
    from rgbhub.platforms.gnome import gnome_migrate

    def dump(answer):
        def dconf_dump(path):
            if isinstance(answer, Exception):
                raise answer
            return answer if path == gnome_migrate.NEW_PATH else ""

        monkeypatch.setattr(gnome_migrate, "dconf_dump", dconf_dump)
        status = ws.main(["dump", "--settings", str(tmp_path / "rgbhub" / "settings.json")])
        assert not (tmp_path / "rgbhub").exists()  # only read
        return status

    return dump


def test_settings_still_in_dconf_are_read_from_there(no_settings_file, capsys):
    assert no_settings_file("[/]\nlcd-brightness=90\nfocused-app='x'\n") == 0
    assert json.loads(capsys.readouterr().out) == {"lcd-brightness": 90}


def test_no_settings_anywhere_still_lets_the_lcd_folder_be_copied(no_settings_file, capsys):
    assert no_settings_file("") == 0
    assert json.loads(capsys.readouterr().out) == {}


def test_settings_that_cannot_be_read_are_not_taken_for_defaults(
    no_settings_file, tmp_path, capsys
):
    from rgbhub.platforms.gnome.gnome_migrate import MigrationError

    assert no_settings_file(MigrationError("no answer")) == 1
    out, err = capsys.readouterr()
    assert out == "" and "no answer" in err
    broken = tmp_path / "settings.json"
    broken.write_text("{ a typo")
    assert ws.main(["dump", "--settings", str(broken)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "settings.json" in err
    text = (INSTALL / "install-windows.sh").read_text()
    assert "NOT copied" in text and "if [[ -n $values ]]; then" in text


def test_settings_read_from_ubuntus_settings_file(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"lcd-brightness": 90, "default-action": "save", "_note": 1}))
    assert ws.main(["dump", "--settings", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"lcd-brightness": 90}


# ---- the update layout ------------------------------------------------------------


class FakeRun:
    def __init__(self, returncode=0, stdout=""):
        self.calls = []
        self.returncode = returncode
        self.stdout = stdout

    def __call__(self, cmd, **kw):
        self.calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, "boom")


def layout(tmp_path, **kw):
    root = tmp_path / "Programs" / "RGB-Hub"
    root.mkdir(parents=True, exist_ok=True)
    kw.setdefault("run", FakeRun())
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("pid_alive", lambda pid: True)
    kw.setdefault("is_hub", lambda pid, started: True)
    return WindowsLayout(
        root, program_files=tmp_path / "Program Files" / "RGB-Hub", data=tmp_path / "rgbhub", **kw
    )


def make_version(root: Path, sha: str, pyproject: str = PYPROJECT) -> Path:
    v = root / "versions" / sha
    shutil.copytree(
        UPDATER_DIR, v / "service/rgbhub/updater", ignore=shutil.ignore_patterns("__pycache__")
    )
    (v / "service/rgbhub/__init__.py").write_text("")
    (v / "service/pyproject.toml").write_text(pyproject)
    for name, text in {
        "helper/rgbhub_ram_helper.py": "# shared checks\n",
        "helper/rgbhub_ram_helper_windows.py": "# windows helper\n",
        "install/windows/finish-setup.ps1": "# finish\n",
        "install/windows/uninstall.ps1": "# uninstall\n",
        "install/windows/approve-privileged.ps1": "# approve\n",
        "install/windows/RGB-Hub-setup.cmd": "@echo off\n",
    }.items():
        (v / name).parent.mkdir(parents=True, exist_ok=True)
        (v / name).write_text(text)
    return v


def write_runtime(data_dir: Path, pid=100, started=1.0):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "runtime.json").write_text(json.dumps({"pid": pid, "started": started}))


def test_windows_requirements_come_from_the_windows_extra(tmp_path):
    v = make_version(tmp_path, A)
    assert windows_requirements(v) == [
        "hidapi==0.14.0.post4",
        "pillow>=11",
        "icoextract==0.3.1",
    ]
    line = next(x for x in PYPROJECT.splitlines() if x.startswith("windows = "))
    for bad in ('["--index-url=http://x", "a"]', '"hidapi"', "[1]"):
        text = PYPROJECT.replace(line, f"windows = {bad}")
        assert text != PYPROJECT
        (v / "service/pyproject.toml").write_text(text)
        with pytest.raises(UpdateError):
            windows_requirements(v)


def test_windows_layout_reuses_site_packages_when_deps_unchanged(tmp_path):
    run = FakeRun()
    lay = layout(tmp_path, run=run)
    a = make_version(lay.root, A)
    (a / "site-packages" / "PIL").mkdir(parents=True)
    (a / "site-packages" / "PIL" / "__init__.py").write_text("# pillow\n")
    lay.activate(a)
    b = make_version(lay.root, B)
    lay.prepare(b)
    assert run.calls == []  # no pip
    assert (b / "site-packages" / "PIL" / "__init__.py").read_text() == "# pillow\n"
    assert not list(b.glob(".site-packages*"))


def test_windows_layout_runs_pip_when_deps_changed(tmp_path):
    run = FakeRun()
    lay = layout(tmp_path, run=run)
    a = make_version(lay.root, A)
    (a / "site-packages").mkdir()
    lay.activate(a)
    b = make_version(lay.root, B, PYPROJECT.replace("icoextract==0.3.1", "icoextract==0.3.2"))
    lay.prepare(b)
    ((cmd),) = run.calls
    assert cmd[0] == str(lay.root / "python" / "python.exe")
    assert cmd[1:3] == ["-I", "-c"]
    assert cmd[4] == str(lay.root / "pip.whl")
    assert "install" in cmd and "--only-binary=:all:" in cmd
    target = cmd[cmd.index("--target") + 1]
    assert Path(target).parent == b
    assert cmd[-3:] == [
        "hidapi==0.14.0.post4",
        "pillow>=11",
        "icoextract==0.3.2",
    ]
    assert (b / "site-packages").is_dir()

    failing = layout(tmp_path, run=FakeRun(returncode=1))
    with pytest.raises(UpdateError):
        failing.prepare(b)


def test_windows_layout_privileged_changes(tmp_path):
    lay = layout(tmp_path)
    new = make_version(lay.root, B)
    installed = lay.program_files
    for name in (
        "helper/rgbhub_ram_helper.py",
        "helper/rgbhub_ram_helper_windows.py",
        "install/windows/finish-setup.ps1",
        "install/windows/uninstall.ps1",
        "install/windows/approve-privileged.ps1",
    ):
        (installed / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(new / name, installed / name)
    assert lay.privileged_changes(None, new) == []

    (new / "helper/rgbhub_ram_helper_windows.py").write_text("# changed\n")
    (installed / "install/windows/uninstall.ps1").unlink()
    (new / "install/windows/RGB-Hub-setup.cmd").write_text("@echo changed\n")  # not privileged
    assert lay.privileged_changes(None, new) == [
        "helper/rgbhub_ram_helper_windows.py",
        "install/windows/uninstall.ps1",
    ]


def test_windows_layout_activate_writes_current_txt(tmp_path):
    lay = layout(tmp_path)
    assert lay.current_commit() is None
    a, b = make_version(lay.root, A), make_version(lay.root, B)
    lay.activate(a)
    assert (lay.root / "current.txt").read_text() == A + "\n"
    lay.activate(b)
    assert lay.current_commit() == B
    assert not list(lay.root.glob(".current*"))
    (lay.root / "current.txt").write_text("..\\..\n")
    assert lay.current_commit() is None


def test_windows_layout_self_check_asks_the_launcher(tmp_path):
    run = FakeRun()
    lay = layout(tmp_path, run=run)
    v = make_version(lay.root, A)
    assert lay.self_check(v)
    assert run.calls == [
        [
            str(lay.root / "python" / "python.exe"),
            "-I",
            str(lay.root / "launcher.py"),
            "--root",
            str(lay.root),
            "--self-check",
            A,
        ]
    ]
    assert not layout(tmp_path, run=FakeRun(returncode=1)).self_check(v)


def test_windows_layout_health(tmp_path):
    lay = layout(tmp_path)
    write_runtime(lay.data, pid=100, started=1.0)
    lay.activate(make_version(lay.root, A))
    lay.restart_hub()
    lay._sleep = lambda s: write_runtime(lay.data, pid=200, started=2.0)  # the new hub
    assert lay.hub_healthy(0)
    assert (lay.root / "updater" / "run.py").is_file()  # a healthy version's updater

    # The new hub went away during the wait: not healthy.
    lay2 = layout(tmp_path / "2", pid_alive=lambda pid: pid != 300)
    write_runtime(lay2.data, pid=100, started=1.0)
    lay2.restart_hub()
    lay2._sleep = lambda s: write_runtime(lay2.data, pid=300, started=3.0)
    assert not lay2.hub_healthy(0)

    # No new start at all.
    lay3 = layout(tmp_path / "3")
    write_runtime(lay3.data, pid=100, started=1.0)
    lay3.restart_hub()
    assert not lay3.hub_healthy(0)


def test_windows_layout_restart_takes_a_tray_versions_runtime_file(tmp_path):
    """Going back to a version with the tray: its hub writes real port and token."""
    run = FakeRun()
    lay = layout(tmp_path, run=run)
    lay.data.mkdir()
    old = {"pid": 100, "port": 4321, "token": "tok", "started": 1.0}
    (lay.data / "runtime.json").write_text(json.dumps(old))
    lay.restart_hub()
    assert run.calls[-1] == ["schtasks", "/Run", "/TN", "RGB-Hub"]


def test_windows_layout_restart_leaves_a_quit_hub_alone(tmp_path):
    """No runtime.json: the owner quit the hub. Do not start it, and do not
    count that against the new version."""
    run = FakeRun()
    lay = layout(tmp_path, run=run)
    lay.restart_hub()
    assert run.calls == []
    assert lay.hub_healthy(0)
    assert not (lay.root / "updater" / "run.py").exists()  # not seen working: no new updater


def test_windows_layout_restart_forces_a_hub_that_will_not_go(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    run = FakeRun()
    sleeps = []
    lay = layout(tmp_path, run=run, sleep=sleeps.append)  # alive whatever is done
    write_runtime(lay.data, pid=100)
    lay.restart_hub()
    ask, end, force, start = run.calls
    assert ask[0].lower().endswith("taskkill.exe") and "System32" in ask[0]
    assert ask[1:] == ["/PID", "100"]  # politely: it leaves the Default look
    assert end == ["schtasks", "/End", "/TN", "RGB-Hub"]
    assert force[1:] == ["/PID", "100", "/T", "/F"]
    assert start == ["schtasks", "/Run", "/TN", "RGB-Hub"]
    assert 15 <= sum(sleeps) <= 25


def test_windows_layout_restart_never_ends_another_program(tmp_path):
    """A hub that died left its runtime.json, and Windows gave its pid away."""
    run = FakeRun()
    sleeps = []
    lay = layout(tmp_path, run=run, sleep=sleeps.append, is_hub=lambda *a: False)
    write_runtime(lay.data, pid=100)
    lay.restart_hub()
    assert [c[:2] for c in run.calls] == [["schtasks", "/End"], ["schtasks", "/Run"]]
    assert sleeps == []


ROOT = "C:\\Users\\me\\AppData\\Local\\Programs\\RGB-Hub"
PYTHONW = ROOT + "\\python\\pythonw.exe"


def process(exe, command, name="pythonw.exe"):
    """What the updater's PowerShell question prints."""
    return json.dumps({"Name": name, "ExecutablePath": exe, "CommandLine": command})


def no_kernel_answer(pid):
    raise OSError("access denied")


@pytest.mark.parametrize(
    "exe, command, is_hub",
    [
        (PYTHONW, "HUB", True),
        (PYTHONW.upper(), "HUB", True),
        ("C:\\Python\\pythonw.exe", "HUB", False),
        (PYTHONW, f'"{PYTHONW}" "{ROOT}\\launcher.py"', False),
        (PYTHONW, f'"{PYTHONW}" -I "{ROOT}\\updater\\run.py" --platform windows --once', False),
        ("C:\\Windows\\notepad.exe", "notepad.exe rgbhub.__main__", False),
    ],
)
def test_windows_layout_recognises_the_hubs_process(exe, command, is_hub):
    if command == "HUB":
        from rgbhub.platforms.windows import launcher

        parts = launcher.child_command(PYTHONW, ["service", "site-packages"], launcher.HUB_ARGS)
        command = subprocess.list2cmdline(parts)
    run = FakeRun(stdout=process(exe, command))
    lay = WindowsLayout(Path(ROOT), run=run, process_info=pytest.fail)
    assert lay._is_hub(100, 1.0) is is_hub
    assert len(run.calls) == 1 and "ProcessId=100" in run.calls[0][-1]


def test_windows_layout_knows_a_pid_nobody_has():
    run = FakeRun(stdout="none\n")
    lay = WindowsLayout(Path(ROOT), run=run, process_info=pytest.fail)
    assert lay._is_hub(100, 1.0) is False


def test_windows_layout_another_accounts_program_is_not_the_hub():
    """Windows names it but keeps its path and command to itself."""
    run = FakeRun(stdout=process(None, None, name="svchost.exe"))
    lay = WindowsLayout(Path(ROOT), run=run, process_info=pytest.fail)
    assert lay._is_hub(100, 1.0) is False


def timed_out(cmd, **kw):
    raise subprocess.TimeoutExpired(cmd, 30)


@pytest.mark.parametrize(
    "run",
    [
        FakeRun(stdout=""),
        FakeRun(returncode=1, stdout="none"),
        FakeRun(stdout="odd"),
        FakeRun(stdout="[]"),
        FakeRun(stdout=process(None, None)),  # a Python, but whose?
        FakeRun(stdout=process(PYTHONW, None)),
        timed_out,
    ],
)
def test_windows_layout_no_answer_is_not_taken_for_no(tmp_path, run):
    asked, sleeps = [], []

    def counted(cmd, **kw):
        asked.append(cmd)
        return run(cmd, **kw)

    def is_hub(process_info):
        lay = WindowsLayout(Path(ROOT), run=counted, sleep=sleeps.append, process_info=process_info)
        return lay._is_hub(100, 1000.0)

    assert is_hub(no_kernel_answer) is None
    assert len(asked) == 2 and len(sleeps) == 1  # asked again before giving up
    # Then without WMI: the program's path, and that it ran when the hub said it had started.
    assert is_hub(lambda pid: (PYTHONW.upper(), 995.0)) is True
    assert is_hub(lambda pid: ("C:\\Windows\\notepad.exe", 995.0)) is False
    # Our Python, but begun later: perhaps the launcher or the updater with the hub's old pid.
    assert is_hub(lambda pid: (PYTHONW, 1500.0)) is None
    # Much earlier: the clock was changed, or not the hub.
    assert is_hub(lambda pid: (PYTHONW, -9000.0)) is None

    def gone(pid):
        raise ProcessLookupError(pid)

    assert is_hub(gone) is False


def test_windows_layout_answers_come_from_the_second_try():
    answers = ["", "none"]
    lay = WindowsLayout(
        Path(ROOT),
        run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, answers.pop(0), ""),
        sleep=lambda s: None,
        process_info=pytest.fail,
    )
    assert lay._is_hub(100, 1.0) is False


def test_windows_layout_restart_leaves_a_hub_it_cannot_tell_alone(tmp_path):
    run = FakeRun()
    lay = layout(tmp_path, run=run, is_hub=lambda *a: None)
    write_runtime(lay.data, pid=100)
    with pytest.raises(RestartPutOff, match="100"):
        lay.restart_hub()
    assert run.calls == []  # neither the hub nor its launcher


def test_windows_layout_restart_never_forces_what_it_no_longer_knows(tmp_path):
    """The hub was asked to end and did not; now Windows does not say what it is."""
    run = FakeRun()
    answers = [True, None]
    lay = layout(tmp_path, run=run, is_hub=lambda *a: answers.pop(0))
    write_runtime(lay.data, pid=100)
    with pytest.raises(RestartPutOff):
        lay.restart_hub()
    (ask,) = run.calls
    assert ask[1:] == ["/PID", "100"]  # asked only; its launcher is still there


@pytest.mark.parametrize(
    "code, stdout, stderr, alive",
    [
        (0, '"pythonw.exe","100","Console","1","9 K"\n', "", True),
        (0, "INFO: No tasks are running which match the specified criteria.\n", "", False),
        (0, "", "INFO: No tasks are running which match the specified criteria.\n", False),
        (1, "", "ERROR: The RPC server is unavailable.\n", True),
        (0, "", "", True),
        (None, "", "", True),
    ],
)
def test_windows_layout_only_a_clear_answer_means_the_process_is_gone(code, stdout, stderr, alive):
    def run(cmd, **kw):
        if code is None:
            timed_out(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)

    assert win_layout._listed_by_tasklist(100, run) is alive


class FakeKernel32:
    """One process, 100, begun at 2026-01-01 00:00 UTC."""

    def __init__(self, exit_code=259, error=0):
        self.exit_code, self.error = exit_code, error
        self.open = 0
        for name in ("OpenProcess", "GetExitCodeProcess", "QueryFullProcessImageNameW"):
            setattr(self, name, self.function(getattr(self, "_" + name)))
        self.GetProcessTimes = self.function(self._GetProcessTimes)
        self.CloseHandle = self.function(self._CloseHandle)

    @staticmethod
    def function(call):  # argtypes and restype can be set on it
        return lambda *args: call(*args)

    def _OpenProcess(self, access, inherit, pid):
        assert pid == 100
        self.open += not self.error
        return None if self.error else 7

    def _GetExitCodeProcess(self, handle, code):
        code._obj.value = self.exit_code
        return 1

    def _QueryFullProcessImageNameW(self, handle, flags, path, size):
        path.value = PYTHONW
        return 1

    def _GetProcessTimes(self, handle, created, *others):
        ticks = 134_116_992_000_000_000
        created._obj.dwHighDateTime, created._obj.dwLowDateTime = ticks >> 32, ticks & 0xFFFFFFFF
        return 1

    def _CloseHandle(self, handle):
        self.open -= 1


def test_windows_layout_asks_the_kernel_about_a_process(monkeypatch):
    def ask(kernel32):
        monkeypatch.setattr("ctypes.WinDLL", lambda name, **kw: kernel32, raising=False)
        monkeypatch.setattr("ctypes.get_last_error", lambda: kernel32.error, raising=False)
        with monkeypatch.context() as patch:
            patch.setattr(win_layout.os, "name", "nt")
            try:
                return win_layout._process_info(100)
            finally:
                assert kernel32.open == 0

    assert ask(FakeKernel32()) == (PYTHONW, 1767225600.0)
    with pytest.raises(ProcessLookupError):
        ask(FakeKernel32(exit_code=0))
    with pytest.raises(ProcessLookupError):
        ask(FakeKernel32(error=87))  # ERROR_INVALID_PARAMETER: nobody has this pid
    with pytest.raises(OSError, match="error 5") as denied:
        ask(FakeKernel32(error=5))
    assert not isinstance(denied.value, ProcessLookupError)


def test_windows_layout_never_busy_or_paused(tmp_path):
    lay = layout(tmp_path)
    assert not lay.busy() and not lay.paused()


def test_windows_default_root(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", "/x/Local")
    assert win_layout.default_root() == Path("/x/Local/Programs/RGB-Hub")


def wheel(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_unpack_wheels(tmp_path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel(
        wheels / "hidapi-0.14.0.post4-cp313-cp313-win_amd64.whl",
        {
            "hid.cp313-win_amd64.pyd": b"binary",
            "hidapi-0.14.0.post4.dist-info/METADATA": b"Name: hidapi",
        },
    )
    wheel(
        wheels / "odd-1.0-py3-none-any.whl",
        {
            "odd/__init__.py": b"",
            "odd-1.0.data/purelib/odd_extra.py": b"# extra",
            "odd-1.0.data/scripts/odd.exe": b"no scripts",
        },
    )
    target = tmp_path / "site-packages"
    unpack_wheels(wheels, target)
    assert (target / "hid.cp313-win_amd64.pyd").read_bytes() == b"binary"
    assert (target / "hidapi-0.14.0.post4.dist-info" / "METADATA").is_file()
    assert (target / "odd" / "__init__.py").is_file()
    assert (target / "odd_extra.py").read_bytes() == b"# extra"
    assert not (target / "odd-1.0.data").exists()

    wheel(wheels / "evil-1.0-py3-none-any.whl", {"../escape.py": b"x"})
    with pytest.raises(UpdateError):
        unpack_wheels(wheels, tmp_path / "other")
    assert not (tmp_path / "escape.py").exists()


def test_first_install_from_ubuntu_unpacks_the_wheels(tmp_path):
    """What install-windows.sh runs: the Store install with wheels, no self-check
    (Windows' Python cannot run on Ubuntu)."""
    source = make_version(tmp_path / "src", A)
    zip_path = tmp_path / "rgbhub.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for path in source.rglob("*"):
            if path.is_file():
                zf.write(path, f"rgbhub-{A}/{path.relative_to(source)}")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel(wheels / "icoextract-0.3.1-py3-none-any.whl", {"icoextract/__init__.py": b"#"})
    root = tmp_path / "Local" / "Programs" / "RGB-Hub"
    lay = WindowsLayout(root, wheels=wheels, run=FakeRun(returncode=1))  # nothing may be run
    install_mod.install(Store(root), lay, zip_path, A, "windows", check=False)
    assert (root / "current.txt").read_text() == A + "\n"
    assert (root / "versions" / A / "site-packages" / "icoextract" / "__init__.py").is_file()
    assert (root / "updater" / "run.py").is_file()
    assert Store(root).load()["current"] == A


# ---- the scripts ------------------------------------------------------------------


SCRIPTS = sorted(p for p in (INSTALL / "windows").glob("*") if p.is_file())


def test_install_windows_sh_parses():
    done = subprocess.run(["bash", "-n", str(INSTALL / "install-windows.sh")], capture_output=True)
    assert done.returncode == 0, done.stderr


def test_windows_scripts_are_ascii():
    names = {p.name for p in SCRIPTS}
    assert {
        "finish-setup.ps1",
        "uninstall.ps1",
        "approve-privileged.ps1",
        "RGB-Hub-setup.cmd",
        "install.ps1",
        "pins.json",
    } <= names
    for path in SCRIPTS:
        path.read_bytes().decode("ascii")  # Windows PowerShell 5.1 reads files as ANSI


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell (pwsh) is not installed")
@pytest.mark.parametrize("path", [p for p in SCRIPTS if p.suffix == ".ps1"], ids=lambda p: p.name)
def test_powershell_scripts_parse(path):
    command = (
        "$e = $null; [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{path}', [ref]$null, [ref]$e) | Out-Null; "
        "if ($e.Count) { $e | ForEach-Object { $_.ToString() }; exit 1 }"
    )
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_setup_cmd_does_nothing_in_a_virtual_machine():
    text = (INSTALL / "windows" / "RGB-Hub-setup.cmd").read_text()
    assert "Win32_ComputerSystem" in text and "QEMU" in text
    assert "-Verb RunAs" in text and "finish-setup.ps1" in text and "@USER@" in text
    assert "wmic" not in text.lower()


def test_windows_install_has_no_edge_or_tray_text():
    """Nothing tells the owner to use a tray icon or window that is gone."""
    files = [p for p in (INSTALL / "windows").iterdir() if p.suffix in (".ps1", ".cmd", ".py")]
    files += [INSTALL / "install-windows.sh", REPO / "service" / "pyproject.toml"]
    files += (REPO / "service" / "rgbhub" / "platforms" / "windows").glob("*.py")
    files += (REPO / "service" / "rgbhub" / "updater").rglob("*.py")
    assert len(files) > 15
    for path in files:
        found = re.search(r"\btray\b|pystray|\bEdge\b|Approve update", path.read_text())
        assert not found, f"{path.name}: {found[0]}"


def test_finish_setup_names_the_tasks_and_services():
    text = (INSTALL / "windows" / "finish-setup.ps1").read_text()
    for needed in (
        "'RGB-Hub'",
        "'RGB-Hub update'",
        "'RGB-Hub RAM'",
        "AD2F1837.OMENCommandCenter",
        "Remove-AppxProvisionedPackage",
        "HPOmenCap",
        "HPOmenCustomCapDriver",
        "HpTouchpointAnalyticsService",
        "hp-one-agent-service",
        "disabled-services.json",
        "ram-key",
        "--key-file",
        "-RunLevel Highest",
        "QEMU",
        "setup.log",
    ):
        assert needed in text, needed
    assert "--owner-sid" not in text


# ---- admin-only Program Files, written from Ubuntu ------------------------------------


def load_install_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ntfs = load_install_module("ntfs_security", INSTALL / "ntfs_security.py")


def test_sid_bytes_match_windows():
    # Administrators as Windows stores it: revision 1, 2 sub-authorities, NT authority 5, 32, 544.
    assert ntfs.sid_bytes("S-1-5-32-544") == bytes.fromhex("01020000000000052000000020020000")
    assert ntfs.sid_bytes("S-1-5-18") == bytes.fromhex("010100000000000512000000")
    for sid in ("S-1-5-32-544", "S-1-5-18", "S-1-5-32-545"):
        assert ntfs.sid_text(ntfs.sid_bytes(sid)) == (sid, len(ntfs.sid_bytes(sid)))


@pytest.mark.parametrize("folder", [True, False])
def test_security_descriptor_decodes_back(folder):
    data = ntfs.descriptor(folder)
    assert len(data) == 20 + 16 + 12 + 8 + (8 + 16) + (8 + 12) + (8 + 16)
    # Header: revision 1, self-relative + DACL protected + DACL present, no SACL.
    assert data[:4] == bytes([1, 0]) + (0x8000 | 0x1000 | 0x0004).to_bytes(2, "little")
    got = ntfs.decode(data)
    inherit = 0x03 if folder else 0
    assert got == {
        "control": 0x9004,
        "owner": "S-1-5-32-544",
        "group": "S-1-5-18",
        "sacl": False,
        "aces": [
            (0, inherit, 0x001F01FF, "S-1-5-32-544"),
            (0, inherit, 0x001F01FF, "S-1-5-18"),
            (0, inherit, 0x001200A9, "S-1-5-32-545"),
        ],
    }
    assert ntfs.is_ours(data, folder)
    assert not ntfs.is_ours(ntfs.descriptor(not folder), folder)
    assert not ntfs.is_ours(b"\x01\x00\x04\x80" + bytes(16), folder)  # Everyone-style junk
    assert not ntfs.is_ours(b"", folder)


def test_secure_tree_sets_every_folder_and_file(tmp_path):
    (tmp_path / "pf" / "python").mkdir(parents=True)
    (tmp_path / "pf" / "python" / "pythonw.exe").write_bytes(b"MZ")
    (tmp_path / "pf" / "helper.py").write_text("#")
    store = {}

    def setxattr(path, name, value, follow_symlinks=True):
        assert name == "system.ntfs_security" and not follow_symlinks
        store[Path(path)] = value

    def getxattr(path, name, follow_symlinks=True):
        return store[Path(path)]

    assert ntfs.secure_tree(tmp_path / "pf", setxattr, getxattr) == 4
    assert store[tmp_path / "pf"] == ntfs.descriptor(True)
    assert store[tmp_path / "pf" / "python" / "pythonw.exe"] == ntfs.descriptor(False)

    with pytest.raises(OSError):  # read back as something else
        ntfs.secure_tree(tmp_path / "pf", setxattr, lambda p, n, follow_symlinks: b"junk")
    (tmp_path / "pf" / "link").symlink_to(tmp_path)
    with pytest.raises(OSError):
        ntfs.secure_tree(tmp_path / "pf", setxattr, getxattr)


def test_ntfs_security_fails_where_it_cannot_be_set(tmp_path, capsys):
    """Not an ntfs3 file system: exit 1, and install-windows.sh stops before copying."""
    assert ntfs.main([str(tmp_path)]) == 1
    assert "admin-only" in capsys.readouterr().err


def test_install_script_makes_program_files_admin_only_before_copying():
    text = (INSTALL / "install-windows.sh").read_text()
    first_secure = text.index('python3 -I "$snap/install/ntfs_security.py" "$pf_new"')
    first_copy = text.index('cp -r "$tmp/python" "$pf_new/python"')
    assert first_secure < first_copy
    assert text.count('ntfs_security.py" "$pf_new"') == 2  # again once everything is in
    assert 'mv "$pf_new" "$program"' in text  # swapped in whole
    assert "merge-base --is-ancestor" in text  # never backwards
    assert "s/$/\\r/" in text and '"$pf_new/install/windows/RGB-Hub-setup.cmd"' in text


# ---- an approved update is checked against GitHub ----------------------------------------


verify = load_install_module("verify_update", INSTALL / "windows" / "verify_update.py")


def approved_version(tmp_path, sha=A):
    v = make_version(tmp_path / "Programs" / "RGB-Hub", sha)
    (v / "install/windows/verify_update.py").write_text("# checker\n")
    return v


class FakeGitHub:
    def __init__(self, version, status="ahead", changed=None, error=None):
        self.version = version
        self.status = status
        self.changed = changed or {}
        self.error = error
        self.asked = []

    def json(self, url):
        self.asked.append(url)
        if self.error:
            raise self.error
        return {"status": self.status}

    def bytes(self, url):
        self.asked.append(url)
        prefix = f"{verify.RAW}/{self.version.name}/"
        assert url.startswith(prefix)
        name = url[len(prefix) :]
        return self.changed.get(name, (self.version / name).read_bytes())


def test_verified_update_stages_githubs_copies(tmp_path):
    v = approved_version(tmp_path)
    gh = FakeGitHub(v, status="identical")
    staging = tmp_path / "staging"
    names = verify.stage(v, staging, gh.json, gh.bytes)
    assert names == [
        "helper/rgbhub_ram_helper.py",
        "helper/rgbhub_ram_helper_windows.py",
        "install/windows/approve-privileged.ps1",
        "install/windows/finish-setup.ps1",
        "install/windows/uninstall.ps1",
        "install/windows/verify_update.py",
    ]
    assert gh.asked[0] == f"https://api.github.com/repos/Konfus-dev/RGB-Hub/compare/{A}...main"
    for name in names:
        assert (staging / name).read_bytes() == (v / name).read_bytes()
    assert not (staging / "install/windows/RGB-Hub-setup.cmd").exists()


def test_verified_update_refuses_a_changed_file(tmp_path):
    v = approved_version(tmp_path)
    gh = FakeGitHub(v, changed={"helper/rgbhub_ram_helper_windows.py": b"# the real one\n"})
    with pytest.raises(verify.Refused, match="rgbhub_ram_helper_windows.py"):
        verify.stage(v, tmp_path / "staging", gh.json, gh.bytes)
    assert not (tmp_path / "staging").exists()


@pytest.mark.parametrize("status", ["behind", "diverged", None])
def test_verified_update_refuses_a_commit_not_on_main(tmp_path, status):
    v = approved_version(tmp_path)
    gh = FakeGitHub(v, status=status)
    with pytest.raises(verify.Refused, match="main"):
        verify.stage(v, tmp_path / "staging", gh.json, gh.bytes)
    assert not (tmp_path / "staging").exists()


def test_verified_update_refuses_odd_folders_and_says_when_github_is_away(tmp_path, capsys):
    odd = tmp_path / "versions" / "not-a-commit"
    (odd / "helper").mkdir(parents=True)
    (odd / "helper" / "x.py").write_text("#")
    gh = FakeGitHub(odd)
    with pytest.raises(verify.Refused):
        verify.stage(odd, tmp_path / "staging", gh.json, gh.bytes)
    assert gh.asked == []

    v = approved_version(tmp_path)
    away = FakeGitHub(v, error=verify.Unreachable("cannot reach GitHub: offline"))
    with pytest.raises(verify.Unreachable):
        verify.stage(v, tmp_path / "staging", away.json, away.bytes)
    assert not (tmp_path / "staging").exists()


def test_verify_update_exit_codes(tmp_path, monkeypatch, capsys):
    v = approved_version(tmp_path)
    staging = str(tmp_path / "staging")

    def unreachable(version, staging):
        raise verify.Unreachable("cannot reach GitHub: offline")

    monkeypatch.setattr(verify, "stage", unreachable)
    assert verify.main(["--from", str(v), "--staging", staging]) == 2
    assert "try again later" in capsys.readouterr().err

    def refuse(version, staging):
        raise verify.Refused("helper/x.py differs")

    monkeypatch.setattr(verify, "stage", refuse)
    assert verify.main(["--from", str(v), "--staging", staging]) == 1
    monkeypatch.setattr(verify, "stage", lambda version, staging: ["helper/x.py"])
    assert verify.main(["--from", str(v), "--staging", staging]) == 0


def test_layout_counts_the_checker_as_privileged(tmp_path):
    lay = layout(tmp_path)
    new = approved_version(tmp_path)
    assert "install/windows/verify_update.py" in lay.privileged_changes(None, new)


def test_finish_setup_checks_approved_updates_and_refuses_links():
    text = (INSTALL / "windows" / "finish-setup.ps1").read_text()
    assert "verify_update.py" in text and "--staging" in text
    assert "Assert-NoReparse" in text and "ReparsePoint" in text
    assert "/setowner" in text  # Program Files only
    assert text.count("/setowner") == 1
    assert "/grant'" not in text and "(OI)(CI)F" not in text  # no grants on the owner's trees
    # The services' note is saved before each service is changed.
    body = text[text.index("function Disable-HpServices") :]
    assert body.index("Save-Record $saved") < body.index("sc.exe config")


@pytest.mark.parametrize("name", ["a b.py", "x%2f..py", "x#y.py", "ünï.py", "a?.ps1"])
def test_verified_update_refuses_odd_file_names(tmp_path, name):
    v = approved_version(tmp_path)
    folder = "helper" if name.endswith(".py") else "install/windows"
    (v / folder / name).write_text("#")
    gh = FakeGitHub(v)
    with pytest.raises(verify.Refused, match="odd file names"):
        verify.stage(v, tmp_path / "staging", gh.json, gh.bytes)
    assert gh.asked == []  # nothing was asked of GitHub
    assert not (tmp_path / "staging").exists()


def restore_function() -> str:
    text = (INSTALL / "install-windows.sh").read_text()
    start = text.index("restore_program_files() {")
    return text[start : text.index("\n}\n", start) + 3]


@pytest.mark.parametrize("program_there", [False, True])
def test_install_swap_is_always_restorable(tmp_path, program_there):
    """A swap stopped after the old copy was moved aside: the old copy goes back;
    with a new copy in place, the old one is removed."""
    program, old = tmp_path / "RGB-Hub", tmp_path / ".RGB-Hub.old"
    (old / "helper").mkdir(parents=True)
    (old / "helper" / "old.py").write_text("#")
    if program_there:
        (program / "helper").mkdir(parents=True)
    script = restore_function() + f'program="{program}"\npf_old="{old}"\nrestore_program_files\n'
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert not old.exists()
    if program_there:
        assert not (program / "helper" / "old.py").exists()
    else:
        assert (program / "helper" / "old.py").is_file()


def test_uninstall_never_deletes_through_links():
    text = (INSTALL / "windows" / "uninstall.ps1").read_text()
    assert "function Find-Reparse" in text and "ReparsePoint" in text
    # Every recursive delete goes through Remove-Folder, which looks for links first.
    assert text.count("Remove-Item -LiteralPath $Folder -Recurse -Force") == 1
    assert len(re.findall(r"Remove-Item[^\n]*-Recurse", text)) == 1
    body = text[text.index("function Remove-Folder") :]
    assert body.index("Find-Reparse $Folder") < body.index("Remove-Item -LiteralPath $Folder")
    assert "Remove-Folder $Roaming" in text


def cleanup_function() -> str:
    text = (INSTALL / "install-windows.sh").read_text()
    start = text.index("cleanup() {")
    return text[start : text.index("\n}\n", start) + 3]


def test_cleanup_remounts_read_only_even_when_every_earlier_step_fails(tmp_path):
    """The exit trap runs under `set -e`. A failing restore (or sync, or rm) must not
    stop it before Windows is made read-only again. Commands are fakes that log."""
    log = tmp_path / "log"
    script = f"""set -euo pipefail
mount() {{ echo "mount $*" >> "{log}"; }}
umount() {{ echo "umount $*" >> "{log}"; }}
sync() {{ echo sync >> "{log}"; return 1; }}
rm() {{ echo "rm $*" >> "{log}"; return 1; }}
restore_program_files() {{ return 1; }}
tmp=/fake/tmp; mounted_here=1; made_rw=1; pf_new=/fake/pf_new; mnt=/fake/mnt
{cleanup_function()}
trap cleanup EXIT
exit 3
"""
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 3, done.stderr  # the original status survives
    lines = log.read_text().splitlines()
    assert "mount -o remount,ro /fake/mnt" in lines
    assert "umount /fake/mnt" in lines
    assert "rm -rf /fake/tmp" in lines
    assert lines.index("mount -o remount,ro /fake/mnt") < lines.index("umount /fake/mnt")


def test_install_from_ubuntu_ignores_a_lock_left_by_windows(tmp_path):
    """A pid in Windows' update.lock means nothing on Ubuntu (it may even be a live
    Linux process): with foreign_lock the install is not blocked; without it, it is."""
    source = make_version(tmp_path / "src", A)
    zip_path = tmp_path / "rgbhub.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for path in source.rglob("*"):
            if path.is_file():
                zf.write(path, f"rgbhub-{A}/{path.relative_to(source)}")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    root = tmp_path / "Local" / "Programs" / "RGB-Hub"
    root.mkdir(parents=True)
    (root / "update.lock").write_text(str(os.getpid()))  # a pid that is alive here
    lay = WindowsLayout(root, wheels=wheels, run=FakeRun(returncode=1))
    with pytest.raises(UpdateError, match="running"):
        install_mod.install(Store(root), lay, zip_path, A, "windows", check=False)
    install_mod.install(Store(root), lay, zip_path, A, "windows", check=False, foreign_lock=True)
    assert (root / "current.txt").read_text() == A + "\n"
    assert not (root / "update.lock").exists()
    assert "foreign_lock=True" in (INSTALL / "install-windows.sh").read_text()


# ---- the install from Windows (install.ps1) -------------------------------------------

PINS = INSTALL / "windows" / "pins.json"
INSTALL_PS1 = INSTALL / "windows" / "install.ps1"
needs_pwsh = pytest.mark.skipif(
    shutil.which("pwsh") is None, reason="PowerShell (pwsh) is not installed"
)


def pwsh_install(body: str) -> str:
    """Run `body` in pwsh after dot-sourcing install.ps1 (only its functions run then)."""
    command = f". '{INSTALL_PS1}'; {body}"
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


def test_pins_are_in_one_file():
    pins = json.loads(PINS.read_text(encoding="ascii"))
    python, pip = pins["python"], pins["pip"]
    version = python["version"]
    assert python["url"] == (
        f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
    )
    major, minor = version.split(".")[:2]
    assert python["pth"] == f"python{major}{minor}._pth"
    assert pip["url"].startswith("https://files.pythonhosted.org/")
    assert pip["url"].endswith(f"/pip-{pip['version']}-py3-none-any.whl")
    for part in (python, pip):
        assert re.fullmatch(r"[0-9a-f]{64}", part["sha256"])
    # Neither script keeps a checksum of its own.
    for script in (INSTALL / "install-windows.sh", INSTALL_PS1):
        text = script.read_text()
        assert "pins.json" in text, script.name
        assert not re.search(r"\b[0-9a-f]{64}\b", text), script.name
        assert version not in text, script.name


def test_install_windows_sh_reads_the_pins():
    text = (INSTALL / "install-windows.sh").read_text()
    block = text[text.index("# pins: begin") : text.index("# pins: end")]
    script = (
        f'pins="{PINS}"\n{block}\n'
        'printf "%s\\n" "$PY_VERSION" "$PY_URL" "$PY_SHA256" "$PY_PTH" "$PIP_URL" "$PIP_SHA256"\n'
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    pins = json.loads(PINS.read_text())
    assert done.stdout.splitlines() == [
        pins["python"]["version"],
        pins["python"]["url"],
        pins["python"]["sha256"],
        pins["python"]["pth"],
        pins["pip"]["url"],
        pins["pip"]["sha256"],
    ]
    assert '"$PIP_SHA256  $pip_whl" | sha256sum --check' in text
    assert '"$PY_SHA256  $cache/$PY_ZIP" | sha256sum --check' in text


@needs_pwsh
def test_install_ps1_reads_the_same_pins(tmp_path):
    out = pwsh_install(
        f"$p = Read-Pins '{PINS}'; "
        "$p.python.version; $p.python.url; $p.python.sha256; $p.python.pth; "
        "$p.pip.url; $p.pip.sha256"
    )
    pins = json.loads(PINS.read_text())
    assert out.splitlines() == [
        pins["python"]["version"],
        pins["python"]["url"],
        pins["python"]["sha256"],
        pins["python"]["pth"],
        pins["pip"]["url"],
        pins["pip"]["sha256"],
    ]
    odd = json.loads(PINS.read_text())
    odd["pip"]["sha256"] = "x" * 64
    (tmp_path / "pins.json").write_text(json.dumps(odd))
    assert (
        pwsh_install(
            f"try {{ Read-Pins '{tmp_path / 'pins.json'}' | Out-Null; 'read' }} "
            "catch { 'refused' }"
        )
        == "refused"
    )


@needs_pwsh
def test_install_ps1_checksum_and_import_site(tmp_path):
    data = tmp_path / "file.zip"
    data.write_bytes(b"python")
    good = hashlib.sha256(b"python").hexdigest()
    assert pwsh_install(
        f"Test-Checksum '{data}' '{good}'; Test-Checksum '{data}' '{'0' * 64}'"
    ).splitlines() == ["True", "False"]
    out = pwsh_install(
        'Enable-ImportSite "python313.zip`r`n.`r`n`r`n#import site`r`n"; '
        "try { Enable-ImportSite \"python313.zip`r`n\" } catch { 'refused' }"
    )
    assert out.splitlines() == ["python313.zip", ".", "", "import site", "", "refused"]


@needs_pwsh
def test_install_ps1_stays_out_of_virtual_machines_and_other_accounts():
    out = pwsh_install(
        "Test-VirtualMachine 'QEMU Standard PC (Q35 + ICH9, 2009)'; "
        "Test-VirtualMachine 'Microsoft Corporation Virtual Machine'; "
        "Test-VirtualMachine 'HP OMEN 45L Gaming Desktop GT22-1xxx'; "
        "Test-OtherAccount $false 'PC\\admin' 'PC\\jercl'; "
        "Test-OtherAccount $true 'PC\\jercl' 'pc\\JERCL'; "
        "Test-OtherAccount $true 'PC\\admin' 'PC\\jercl'; "
        "Test-OtherAccount $true 'PC\\admin' ''"
    )
    assert out.splitlines() == ["True", "True", "False", "False", "False", "True", "True"]


@needs_pwsh
def test_install_ps1_knows_what_is_installed_and_what_to_do(tmp_path):
    root = tmp_path / "RGB-Hub"

    def state(tasks: bool) -> list[str]:
        flag = "$true" if tasks else "$false"
        out = pwsh_install(f"$s = Get-InstallState '{root}' {flag}; $s.State; [string]$s.Version")
        return (out.splitlines() + [""])[:2]

    assert state(True) == ["new", ""]  # nothing there (tasks alone do not count)
    root.mkdir()
    (root / "current.txt").write_text("not a commit\n")
    assert state(True) == ["new", ""]
    (root / "current.txt").write_text(A + "\n")
    assert state(True) == ["new", ""]  # names a version that is not there
    finish = root / "versions" / A / "install" / "windows" / "finish-setup.ps1"
    finish.parent.mkdir(parents=True)
    finish.write_text("#")
    assert state(False) == ["new", ""]  # no Python, no pip.whl: everything again
    (root / "python").mkdir()
    (root / "python" / "python.exe").write_text("#")
    assert state(False) == ["new", ""]  # still no pip.whl
    (root / "pip.whl").write_text("#")
    # (pwsh on Linux joins with "\", which is fine on Windows; compare the name only)
    assert state(False)[0] == "unfinished" and state(False)[1].endswith(A)
    assert state(True)[0] == "installed"

    def steps(state: str, repair: bool) -> str:
        flag = "$true" if repair else "$false"
        return pwsh_install(f"(Get-Steps '{state}' {flag}) -join ','")

    assert steps("new", False) == "python,version,setup"
    assert steps("unfinished", False) == "setup"
    assert steps("installed", False) == ""
    for state_ in ("new", "unfinished", "installed"):
        assert steps(state_, True) == "python,version,setup"


@needs_pwsh
def test_install_ps1_leaves_a_pc_where_konfusion_runs_rgb_hub(tmp_path):
    """-Repair too: otherwise two hubs would run."""
    local = tmp_path / "Users/me/AppData/Local"
    manifest = tmp_path / "Users/me/AppData/Roaming/Konfusion/plugins/rgbhub.toml"
    manifest.parent.mkdir(parents=True)
    manifest.touch()
    (local / "Programs/RGB-Hub").mkdir(parents=True)
    marker = local / "Programs/RGB-Hub/managed"
    marker.touch()
    script = tmp_path / "install.ps1"  # as an owner's: Linux' PowerShell knows no accounts
    who = "[Security.Principal.WindowsIdentity]::GetCurrent()"
    text = INSTALL_PS1.read_text().replace(who, "@{ Name = 'PC\\me' }")
    admin = text.index("    $elevated = (New-Object")
    text = (
        text[:admin] + "    $elevated = $false\n" + text[text.index("    if (Test-OtherAccount") :]
    )
    script.write_text(text)
    command = (
        "function Get-CimInstance { @{ Manufacturer = 'HP'; Model = 'OMEN' } }; "
        "function Get-ScheduledTask { }; function Invoke-WebRequest { throw 'went on' }; "
        f"& '{script}' -Repair; exit $LASTEXITCODE"
    )
    home = tmp_path / "Users/me"
    env = {**os.environ, "SystemDrive": str(tmp_path), "USERPROFILE": str(home)}
    env |= {"LOCALAPPDATA": str(local), "APPDATA": str(home / "AppData/Roaming")}

    def run():
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    done = run()
    assert done.returncode == 1 and marker.exists()
    assert "Switch RGB Hub off in Konfusion's Settings first" in done.stdout
    assert "If Konfusion is no longer installed, delete" in done.stdout
    assert str(manifest) in done.stdout.replace("\\", "/")
    manifest.unlink()
    shutil.copy(INSTALL / "windows/pins.json", tmp_path)
    assert "went on" in run().stdout


def test_install_ps1_installs_with_the_updaters_own_code():
    text = INSTALL_PS1.read_text()
    # The same boot line as install-user.sh / install-batocera.sh.
    boot = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from rgbhub.updater.install import main; sys.exit(main(sys.argv[1:]))"
    )
    assert boot in text and boot in (INSTALL / "install-batocera.sh").read_text()
    assert "--platform windows --from-github --root $Root" in text
    assert "service\\rgbhub\\platforms\\windows\\launcher.py" in text
    assert "'pip.whl'" in text
    # One admin prompt, for that version's finish-setup.ps1 in its first-install mode.
    assert text.count("-Verb RunAs") == 1
    assert "-FirstInstall -From" in text and "install\\windows\\finish-setup.ps1" in text
    assert '-PythonZip `"$PythonZip`"' in text and "Invoke-Setup $version $user $zip" in text
    # The zip is downloaded (and checked) on every path that reaches the setup.
    main = text[text.index("$version = $found.Version") :]
    first = main.index("$zip = Get-Checked $pins.python")
    assert first < main.index("if ($steps -contains 'python')")
    # Never the settings; an existing settings.json stays as it is.
    assert "settings.json" not in text.replace("an existing %APPDATA%\\rgbhub\\settings.json", "")
    assert "'qemu|virtual'" in text
    for name in ("'RGB-Hub'", "'RGB-Hub update'", "'RGB-Hub RAM'"):
        assert name in text


def test_finish_setup_first_install_puts_program_files_in_place_then_checks_with_github():
    text = (INSTALL / "windows" / "finish-setup.ps1").read_text()
    assert "[switch]$FirstInstall" in text
    body = text[text.index("function Install-First") :]
    body = body[: body.index("\n}\n")]
    expand = text[text.index("function Expand-Python") :]
    body = body.replace("Expand-Python $copy $pins", expand[: expand.index("\n}\n")])
    assert "Get-VersionFolder $Version" in body
    assert "Assert-NoReparse $full -Tree" in body
    assert "verify_update.py" in body
    # Python: never the owner's copy; the zip is copied in, then checked, then unpacked.
    assert "AppRoot" not in body
    assert body.index("Copy-Item -LiteralPath $Zip -Destination $copy") < body.index(
        "Test-Checksum $Copy $Pins.python.sha256"
    )
    assert body.index("Test-Checksum $Copy") < body.index("Expand-PinnedPython $Copy")
    assert '. "$PSScriptRoot\\install.ps1"' in body
    assert "Stop-ScheduledTask -TaskName 'RGB-Hub RAM'" in body
    # In the main part: Program Files first, then GitHub's admin parts, then the usual setup.
    main = text[text.index("if ($FirstInstall) {\n        if (-not $From)") :]
    assert main.index("Install-First $From") < main.index("Install-Approved $From")
    assert main.index("Install-Approved $From") < main.index("Reset-ProgramFolder\n")
    assert main.index("Reset-ProgramFolder\n") < main.index("Register-Tasks $Owner")


def test_the_installer_is_not_an_admin_part(tmp_path):
    """install.ps1 runs with the owner's rights: a change to it alone asks for no approval."""
    lay = layout(tmp_path)
    new = approved_version(tmp_path)
    (new / "install/windows/install.ps1").write_text("# installer\n")
    assert "install/windows/install.ps1" not in lay.privileged_changes(None, new)
    assert "install/windows/install.ps1" not in verify.privileged_files(new)
    assert "install/windows/finish-setup.ps1" in verify.privileged_files(new)
    assert win_layout.NOT_PRIVILEGED == verify.NOT_PRIVILEGED == {"install.ps1"}


def install_first_script(program: Path, approot: Path, zip_path: Path, sha256: str) -> str:
    """finish-setup.ps1's Install-First with its helpers, run in pwsh with stand-ins."""
    text = (INSTALL / "windows" / "finish-setup.ps1").read_text()

    def function(name):
        start = text.index(f"function {name}")
        return text[start : text.index("\n}\n", start) + 3]

    pins = json.loads(PINS.read_text())
    pins["python"]["sha256"] = sha256
    folder = zip_path.parent / "scripts"
    folder.mkdir()
    shutil.copy(INSTALL_PS1, folder / "install.ps1")
    (folder / "pins.json").write_text(json.dumps(pins))
    body = "".join(
        function(n) for n in ("Test-Reparse", "Assert-NoReparse", "Expand-Python", "Install-First")
    ).replace("$PSScriptRoot", "$ScriptsFolder")
    return (
        "$ErrorActionPreference = 'Stop'; $PSStyle.OutputRendering = 'PlainText'; "
        "function Say($t) { Write-Host $t }; function Stop-ScheduledTask { }; "
        # (its Windows paths are checked on Windows; here: the folder as given)
        "function Get-VersionFolder($v) { $v }; "
        f"$ScriptsFolder = '{folder}'; $Program = '{program}'; $AppRoot = '{approot}'; "
        f"$PythonNote = 'rgbhub-python.txt'; {body}; "
        f"Install-First '{approot}/versions/{A}' '{zip_path}'"
    )


@needs_pwsh
@pytest.mark.parametrize("good", [True, False])
def test_first_install_unpacks_python_from_the_checked_zip(tmp_path, good):
    approot = tmp_path / "RGB-Hub"
    version = approot / "versions" / A
    (version / "install" / "windows").mkdir(parents=True)
    (version / "install" / "windows" / "verify_update.py").write_text("# checker\n")
    (approot / "python").mkdir()
    (approot / "python" / "python.exe").write_text("the owner's copy")  # never used
    zip_path = tmp_path / "dl" / "python.zip"
    zip_path.parent.mkdir()
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("python.exe", "python.org's")
        zf.writestr("python313._pth", "python313.zip\r\n.\r\n#import site\r\n")
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest() if good else "0" * 64
    program = tmp_path / "Program Files" / "RGB-Hub"
    command = install_first_script(program, approot, zip_path, digest)
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if good:
        assert done.returncode == 0, done.stdout + done.stderr
        assert (program / "python" / "python.exe").read_text() == "python.org's"
        assert "\nimport site" in (program / "python" / "python313._pth").read_text()
        assert (program / "install" / "windows" / "verify_update.py").is_file()
        assert sorted(p.name for p in program.iterdir()) == ["install", "python"]
    else:
        assert done.returncode != 0
        assert "checksum differs" in done.stdout + done.stderr
        assert not (program / "python").exists()
        assert not (program / "python-download.zip").exists()

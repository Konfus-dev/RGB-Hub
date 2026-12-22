# SPDX-License-Identifier: GPL-3.0-or-later
"""Konfusion installs a version from a verified tree, confirms it, or goes back.

Every root is a temporary folder and every program call goes to a fake `run`;
only the updater's own copy is really started (with --check)."""

import json
import os
import re
import shutil
import tomllib
from pathlib import Path

import pytest
from test_layouts import FakeRun, gnome, make_version
from test_updater import FakeGitHub
from test_windows_install import layout as windows

from rgbhub.updater import UpdateError
from rgbhub.updater import __main__ as cli
from rgbhub.updater import install as install_mod
from rgbhub.updater.flow import update_once
from rgbhub.updater.layouts.gnome import APP_ID, UUID
from rgbhub.updater.stable import can_go_back, refresh_updater_copy
from rgbhub.updater.store import Store

A, B, C = "a" * 40, "b" * 40, "c" * 40
REPO = Path(__file__).resolve().parents[2]
LAUNCHER = "service/rgbhub/platforms/windows/launcher.py"
ELEVATES_OR_RESTARTS = re.compile(
    r"pkexec|sudo|runas|systemctl|systemd-run|schtasks|taskkill|notify-send|setup\.sh"
)


def tree(tmp_path, sha):
    """What Konfusion exports: the files of one commit, with this checkout's own templates."""
    src = make_version(tmp_path / f"export-{sha[:3]}", sha)
    shutil.copytree(REPO / "install/konfusion", src / "install/konfusion")
    for name in ("install/enable-gnome-extension.py", LAUNCHER, "service/pyproject.toml"):
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, src / name)
    shutil.copytree(REPO / "frontends/web", src / "frontends/web")
    (src / "frontends/web/version.js").write_text(sha)
    icon = f"frontends/gnome-shell/icons/hicolor/scalable/apps/{APP_ID}.svg"
    (src / icon).parent.mkdir(parents=True)
    (src / icon).write_text("<svg/>")
    for name in ("helper/rgbhub_ram_helper_windows.py", "install/windows/finish-setup.ps1"):
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text("# admin\n")
    return src


class Pc:
    """One system's layout in temporary folders, and Konfusion's calls on it."""

    def __init__(self, platform, tmp_path, monkeypatch, capsys):
        self.platform, self.tmp, self.capsys = platform, tmp_path, capsys
        self.run = FakeRun()
        if platform == "gnome":
            self.layout = gnome(
                tmp_path,
                run=self.run,
                units=tmp_path / "units",
                applications=tmp_path / "applications",
                icons=tmp_path / "icons",
            )
        else:
            self.layout = windows(tmp_path, run=self.run)
            (self.layout.root / "python").mkdir()
        self.root = self.layout.root
        self.store = Store(self.root)
        self.plugins = tmp_path / "plugins"
        self.plugins.mkdir()
        monkeypatch.setenv("KONFUSION_PLUGINS", str(self.plugins))
        monkeypatch.setattr(install_mod, "load_layout", lambda *_: (self.layout, self.root))
        monkeypatch.setattr(cli, "load_layout", lambda *_: (self.layout, self.root))
        self.monkeypatch = monkeypatch

    def install(self, sha, src=None):
        """-> (exit code, the lines it printed)"""
        src = src or tree(self.tmp / f"t{len(list(self.tmp.glob('t*')))}", sha)
        args = ["--platform", self.platform, "--managed", "--tree", str(src), "--sha", sha]
        code = install_mod.main(args)
        out = self.capsys.readouterr()
        self.said = out.err
        return code, out.out.splitlines()

    def hook(self, flag, sha):
        self.monkeypatch.setenv("KONFUSION_COMMIT", sha)
        code = cli.main(["--platform", self.platform, flag])
        out = self.capsys.readouterr()
        return code, (out.out + out.err).strip().splitlines()

    def standalone(self, sha):
        """A PC whose own updater installed `sha`."""
        version = make_version(self.root, sha)
        self.layout.activate(version)
        self.store.set_current(sha, previous=None)
        refresh_updater_copy(version, self.root, self.platform)
        main = self.root / "updater/rgbhub/updater/__main__.py"
        text = main.read_text().replace("--rollback", "--gone").replace("--confirm", "--gone2")
        main.write_text(text.replace("; {CAN_GO_BACK}", ""))  # one from before Konfusion
        self.run.calls.clear()
        return version

    def pending(self):
        return self.store.load()["pending"]

    def programs(self):
        calls = [c[0] if isinstance(c, tuple) else c for c in self.run.calls]
        return [" ".join(map(str, c)) for c in calls]


@pytest.fixture(params=["gnome", "windows"])
def pc(request, tmp_path, monkeypatch, capsys):
    return Pc(request.param, tmp_path, monkeypatch, capsys)


@pytest.fixture
def ubuntu(tmp_path, monkeypatch, capsys):
    return Pc("gnome", tmp_path, monkeypatch, capsys)


@pytest.fixture
def win(tmp_path, monkeypatch, capsys):
    return Pc("windows", tmp_path, monkeypatch, capsys)


def items(lines):
    return [x for x in lines if x.startswith("ADMIN-ITEM: ")]


# ---- installing --------------------------------------------------------------------


def test_managed_install_from_tree_switches_current_and_marks_pending(pc):
    old = pc.standalone(A)
    code, _ = pc.install(B)
    assert code == 0, pc.said
    assert pc.layout.current_commit() == B
    version = pc.store.version_dir(B)
    assert (version / "service/rgbhub/updater/flow.py").is_file() and old.is_dir()
    state = pc.store.load()
    assert state["pending"] == {"sha": B, "from": A} and state["current"] == A
    assert not (pc.root / "update.lock").exists()


def test_first_install_on_a_clean_pc_can_be_confirmed(pc):
    code, lines = pc.install(A)
    assert code == 0, pc.said
    assert pc.layout.current_commit() == A and pc.pending() is None
    assert pc.store.load()["current"] == A
    # Nothing was there to confirm or go back with: this version's own copy is.
    assert can_go_back(pc.root, pc.platform)
    assert pc.hook("--confirm", A)[0] == 0
    assert items(lines)[0].startswith("ADMIN-ITEM: rgbhub/setup|")


def test_managed_install_prints_progress_and_admin_item(ubuntu):
    code, lines = ubuntu.install(A)
    assert code == 0
    steps = [re.fullmatch(r"PROGRESS: (\d{1,3})\|(\S.*)", x) for x in lines if "PROGRESS" in x]
    assert all(steps) and len(steps) >= 4
    numbers = [int(m[1]) for m in steps]
    assert numbers == sorted(numbers) and numbers[-1] == 100
    assert len(items(lines)) == 1 and items(lines)[0].startswith("ADMIN-ITEM: rgbhub/setup|")

    # The admin part is there but older: only a refresh, naming what changed.
    src = ubuntu.store.version_dir(A)
    for name, installed in install_mod_privileged():
        target = ubuntu.tmp / "sys" / installed
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((src / name).read_text().replace("@USER@", "owner"))
    assert items(ubuntu.install(B)[1]) == []  # all as it should be: no prompt
    (ubuntu.tmp / "sys/usr/local/lib/rgbhub/rgbhub_ram_helper.py").write_text("# older\n")
    assert items(ubuntu.install(C)[1]) == ["ADMIN-ITEM: rgbhub/refresh|helper/rgbhub_ram_helper.py"]
    # Setup did not get to its end: all of it again.
    (ubuntu.tmp / "sys/etc/systemd/system/rgbhub-ram.socket").unlink()
    assert items(ubuntu.install(C)[1])[0].startswith("ADMIN-ITEM: rgbhub/setup|")


def install_mod_privileged():
    from rgbhub.updater.layouts.gnome import PRIVILEGED

    return PRIVILEGED


def test_windows_admin_items(win):
    code, lines = win.install(A)
    assert code == 0, win.said
    assert items(lines)[0].startswith("ADMIN-ITEM: rgbhub/setup|")
    program = win.layout.program_files
    src = win.store.version_dir(A)
    for folder in ("helper", "install/windows"):
        shutil.copytree(src / folder, program / folder)
    (program / "python").mkdir()
    (program / "python/pythonw.exe").touch()
    assert items(win.install(B)[1]) == []
    (program / "helper/rgbhub_ram_helper_windows.py").write_text("# older\n")
    assert items(win.install(C)[1]) == [
        "ADMIN-ITEM: rgbhub/refresh|helper/rgbhub_ram_helper_windows.py"
    ]


def test_manifest_written_only_when_one_exists(pc):
    assert pc.install(A)[0] == 0
    assert list(pc.plugins.iterdir()) == []  # the move writes the first ones
    (pc.plugins / "rgbhub.toml").write_text("id = 'rgbhub' # older\n")
    assert pc.install(B)[0] == 0
    assert [p.name for p in pc.plugins.iterdir()] == ["rgbhub.toml"]
    data = tomllib.loads((pc.plugins / "rgbhub.toml").read_text())
    assert data["dir"].startswith(str(pc.root)) and "@ROOT@" not in str(data)

    # Going back brings the older version's own manifest back.
    template = "linux" if pc.platform == "gnome" else "windows"
    old = pc.store.version_dir(A) / f"install/konfusion/{template}/rgbhub.toml"
    old.write_text(old.read_text() + "\n# A's\n")
    assert pc.hook("--rollback", B)[0] == 0
    assert (pc.plugins / "rgbhub.toml").read_text().endswith("# A's\n")


def test_managed_install_never_restarts_or_elevates(pc):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    assert pc.hook("--confirm", B)[0] == 0
    assert pc.install(C)[0] == 0
    assert pc.hook("--rollback", C)[0] == 0
    assert pc.programs() != []
    assert not [c for c in pc.programs() if ELEVATES_OR_RESTARTS.search(c)]
    assert not (pc.tmp / "units").exists()  # none of the standalone units


def test_settings_are_never_made_or_changed(pc, tmp_path):
    settings = tmp_path / "Roaming/rgbhub/settings.json"
    assert pc.install(A)[0] == 0
    assert not list(tmp_path.rglob("settings.json"))
    settings.parent.mkdir(parents=True)
    settings.write_text('{"lcd-brightness": 10}')
    assert pc.install(B)[0] == 0
    assert settings.read_text() == '{"lcd-brightness": 10}'


def test_managed_ubuntu_gets_the_konfusion_launcher_and_the_extension(ubuntu):
    assert ubuntu.install(A)[0] == 0
    entry = (ubuntu.tmp / "applications" / f"{APP_ID}.desktop").read_text()
    client = Path.home() / ".local/share/konfusion/hub/konfusion_client.py"
    assert f'Exec=python3 "{client}" open rgbhub\n' in entry
    assert os.readlink(ubuntu.tmp / "extensions" / UUID).startswith(str(ubuntu.root / "current"))
    enabled = [c for c in ubuntu.programs() if "enable-gnome-extension.py" in c]
    assert len(enabled) == 1
    assert ubuntu.install(B)[0] == 0  # the owner may have switched it off since: once only
    assert [c for c in ubuntu.programs() if "enable-gnome-extension.py" in c] == enabled


def test_managed_windows_gets_the_launcher_and_the_page_of_the_active_version(win):
    old = win.standalone(A)
    (win.root / "launcher.py").write_text("# the tray version's\n")
    assert win.install(B)[0] == 0
    assert "--once" in (win.root / "launcher.py").read_text()
    # The version checked itself with its own launcher, not with the old one.
    check = next(c for c in win.programs() if "--self-check" in c)
    assert str(win.store.version_dir(B) / LAUNCHER) in check
    page = win.root / "frontends/web"
    assert (page / "index.html").is_file() and (page / "version.js").read_text() == B
    (win.store.version_dir(B) / "frontends/web/only-in-b.js").touch()
    assert win.install(C)[0] == 0
    assert (page / "version.js").read_text() == C and not (page / "only-in-b.js").exists()
    assert win.hook("--rollback", C)[0] == 0
    assert (page / "version.js").read_text() == B
    # Nothing Linux-only there, and a version without --once never brings its launcher back.
    assert not (win.root / "current").exists() and not list(win.root.glob("*.desktop"))
    (old / LAUNCHER).parent.mkdir(parents=True)
    (old / LAUNCHER).write_text("# older\n")
    win.layout.managed = True
    win.layout.activate(old)
    assert "--once" in (win.root / "launcher.py").read_text()


# ---- what can go wrong ----------------------------------------------------------------


def snapshot(pc):
    return (
        pc.layout.current_commit(),
        pc.store.load(),
        {p.name: p.read_bytes() for p in pc.plugins.iterdir()},
        sorted(p.name for p in (pc.root / "versions").iterdir()),
        (pc.root / "managed").exists(),
    )


@pytest.mark.parametrize("step", ["prepare", "self_check", "activate"])
def test_failed_managed_install_changes_nothing_and_says_so(pc, step, monkeypatch):
    pc.standalone(A)
    (pc.plugins / "rgbhub.toml").write_text("id = 'rgbhub'\n")
    before = snapshot(pc)
    real = getattr(pc.layout, step)

    def fail(version):
        if Path(version).name == A:
            return real(version)
        if step == "self_check":
            return False
        raise UpdateError("no network")

    monkeypatch.setattr(pc.layout, step, fail)
    code, lines = pc.install(B)
    assert code == 1 and items(lines) == [] and "PROGRESS: 100|" not in "\n".join(lines)
    assert pc.said.strip()
    assert snapshot(pc) == before
    monkeypatch.undo()


def test_failed_manifest_write_goes_back(pc, monkeypatch):
    pc.standalone(A)
    (pc.plugins / "rgbhub.toml").write_text("id = 'rgbhub'\n")
    before = snapshot(pc)

    def full(path, data):
        if data != b"id = 'rgbhub'\n":
            raise OSError("disk full")
        path.write_bytes(data)

    monkeypatch.setattr("rgbhub.updater.manifests.write_file", full)
    assert pc.install(B)[0] == 1
    assert snapshot(pc) == before


DISK_FULL = OSError(28, "No space left on device")
HELD_OPEN = PermissionError(13, "The process cannot access the file")


def failing_after_the_switch(pc, monkeypatch, why, undo_too):
    """Everything up to the switch to B works, then `why`; going back to A fails as well."""
    pc.standalone(A)
    pc.failed = False
    (pc.plugins / "rgbhub.toml").write_text("id = 'rgbhub'\n")
    activate = pc.layout.activate

    def switch(version):
        if undo_too and pc.layout.current_commit() == B:
            raise why
        activate(version)

    def write(plugins, texts):
        (pc.plugins / "rgbhub.toml").write_text("half\n")
        pc.failed = True
        raise why

    monkeypatch.setattr(pc.layout, "activate", switch)
    monkeypatch.setattr(install_mod.manifests, "write", write)


@pytest.mark.parametrize("why", [DISK_FULL, HELD_OPEN], ids=["disk full", "held open"])
def test_a_failed_undo_keeps_the_version_that_is_active(pc, monkeypatch, why):
    with monkeypatch.context() as m:
        failing_after_the_switch(pc, m, why, undo_too=True)
        assert pc.install(B)[0] == 1
        assert why.strerror in pc.said
    # What `current` names is there, so the hub has a version to run.
    assert pc.layout.current_commit() == B
    assert (pc.store.version_dir(B) / "service/rgbhub/updater/flow.py").is_file()
    # The rest was undone all the same, and the way back is still known.
    assert (pc.plugins / "rgbhub.toml").read_text() == "id = 'rgbhub'\n"
    assert not (pc.root / "managed").exists()
    assert pc.pending() == {"sha": B, "from": A} and pc.store.load()["current"] == A
    assert pc.hook("--rollback", B)[0] == 0
    assert pc.layout.current_commit() == A and not pc.store.version_dir(B).exists()


def test_the_next_install_works_after_a_failed_undo(pc, monkeypatch):
    with monkeypatch.context() as m:
        failing_after_the_switch(pc, m, DISK_FULL, undo_too=True)
        assert pc.install(B)[0] == 1
    assert pc.install(B)[0] == 0
    assert pc.pending() == {"sha": B, "from": A} and (pc.root / "managed").exists()


@pytest.mark.parametrize("broken", ["manifests", "state"])
def test_one_undo_step_that_fails_does_not_stop_the_others(pc, monkeypatch, broken):
    with monkeypatch.context() as m:
        failing_after_the_switch(pc, m, DISK_FULL, undo_too=False)

        def fail(*_):
            raise DISK_FULL

        if broken == "manifests":
            m.setattr(install_mod.manifests, "put_back", fail)
        else:
            save = Store.save

            def full(store, state):
                if pc.failed:
                    raise DISK_FULL
                save(store, state)

            m.setattr(Store, "save", full)
        assert pc.install(B)[0] == 1
    assert pc.layout.current_commit() == A
    assert not (pc.root / "managed").exists()
    if broken == "manifests":
        assert pc.store.load()["pending"] is None
    else:
        assert (pc.plugins / "rgbhub.toml").read_text() == "id = 'rgbhub'\n"
    assert pc.store.version_dir(A).is_dir() and not pc.store.version_dir(B).exists()
    assert pc.install(B)[0] == 0 and pc.pending() == {"sha": B, "from": A}


def test_a_clean_pc_where_the_undo_fails_keeps_what_is_active(pc, monkeypatch):
    def fail(*_):
        raise HELD_OPEN

    with monkeypatch.context() as m:
        m.setattr(install_mod.manifests, "write", fail)
        m.setattr(pc.layout, "deactivate", fail)
        assert pc.install(A)[0] == 1
    assert pc.layout.current_commit() == A and pc.store.version_dir(A).is_dir()
    assert not (pc.root / "managed").exists()


def test_interrupted_install_is_finished_by_the_next_one(pc, monkeypatch):
    pc.standalone(A)
    (pc.plugins / "rgbhub.toml").write_text("id = 'rgbhub'\n")

    class Killed(BaseException):
        pass

    def killed(*_):
        raise Killed

    for name in ("prepare", "activate"):
        with monkeypatch.context() as m:
            m.setattr(pc.layout, name, killed)
            with pytest.raises(Killed):
                pc.install(B)
        assert pc.layout.current_commit() == A
    with monkeypatch.context() as m:  # switched, but the manifests not yet written
        m.setattr(install_mod.manifests, "write", killed)
        with pytest.raises(Killed):
            pc.install(B)
    assert pc.layout.current_commit() == B
    assert pc.install(B)[0] == 0
    assert pc.pending() == {"sha": B, "from": A}
    assert "@ROOT@" not in (pc.plugins / "rgbhub.toml").read_text()
    assert "dir" in tomllib.loads((pc.plugins / "rgbhub.toml").read_text())


def test_a_lock_left_by_an_ended_windows_run_is_taken_over(win):
    (win.root / "update.lock").write_text("4242")
    code, _ = win.install(A)
    assert code == 1 and "running right now" in win.said  # that process lives
    win.layout._pid_alive = lambda pid: False
    assert win.install(A)[0] == 0


def test_reinstalling_the_running_version_leaves_a_good_one_alone(pc):
    src = tree(pc.tmp / "src", A)
    pc.standalone(B)
    assert pc.install(A, src)[0] == 0
    version = pc.store.version_dir(A)
    inode = version.stat().st_ino
    pc.run.calls.clear()
    assert pc.install(A, src)[0] == 0
    assert version.stat().st_ino == inode
    assert pc.pending() == {"sha": A, "from": B}  # still on trial
    assert not [c for c in pc.programs() if "install" in c.split()]  # no pip: works offline
    assert pc.hook("--confirm", A)[0] == 0
    assert pc.install(A, src)[0] == 0
    state = pc.store.load()
    assert state["pending"] is None and (state["current"], state["previous"]) == (A, B)


def test_reinstalling_repairs_a_damaged_version_or_keeps_it(pc, monkeypatch):
    src = tree(pc.tmp / "src", A)
    assert pc.install(A, src)[0] == 0
    version = pc.store.version_dir(A)
    helper = version / "helper/rgbhub_ram_helper.py"
    helper.write_text("# damaged\n")
    with monkeypatch.context() as m:

        def offline(_):
            raise UpdateError("no network")

        m.setattr(pc.layout, "prepare", offline)
        assert pc.install(A, src)[0] == 1
    assert helper.read_text() == "# damaged\n"  # what runs is still there, whole
    assert pc.install(A, src)[0] == 0
    assert helper.read_text() == "# helper\n"


def damaged(pc):
    """A is active and damaged -> (its files as Konfusion exports them, the damaged one)"""
    src = tree(pc.tmp / "src", A)
    assert pc.install(A, src)[0] == 0
    helper = pc.store.version_dir(A) / "helper/rgbhub_ram_helper.py"
    helper.write_text("# damaged\n")
    return src, helper


def test_a_damaged_version_stays_in_place_while_it_is_made_again(pc, monkeypatch):
    src, helper = damaged(pc)
    active = pc.store.version_dir(A)
    seen = []
    for step in ("prepare", "self_check"):
        real = getattr(pc.layout, step)

        def look(version, step=step, real=real):
            assert helper.is_file() and (active / "service").is_dir()  # the hub runs from it
            if Path(version) != active:
                seen.append(step)
                assert (Path(version) / "helper/rgbhub_ram_helper.py").read_text() == "# helper\n"
            return real(version)

        monkeypatch.setattr(pc.layout, step, look)
    assert pc.install(A, src)[0] == 0
    assert seen == ["prepare", "self_check"]
    assert helper.read_text() == "# helper\n"
    assert [p.name for p in (pc.root / "versions").iterdir()] == [A]


def test_a_damaged_versions_libraries_are_not_copied_into_the_new_one(win):
    src, _ = damaged(win)
    libraries = win.store.version_dir(A) / "site-packages"
    (libraries / "broken.py").write_text("damaged")
    win.run.calls.clear()
    assert win.install(A, src)[0] == 0
    assert not (libraries / "broken.py").exists()
    assert [c for c in win.programs() if "pip.whl" in c]


def test_a_damaged_version_that_is_held_open_stays_and_that_is_said(pc, monkeypatch):
    src, helper = damaged(pc)
    rename = os.rename

    def held(old, new):
        if Path(old) == pc.store.version_dir(A):
            raise HELD_OPEN
        rename(old, new)

    with monkeypatch.context() as m:
        m.setattr(os, "rename", held)
        assert pc.install(A, src)[0] == 1 and "in use" in pc.said
    assert helper.read_text() == "# damaged\n" and pc.layout.current_commit() == A
    assert [p.name for p in (pc.root / "versions").iterdir()] == [A]


@pytest.mark.parametrize("done", [1, 2])
def test_a_repair_ended_in_the_middle_of_the_swap_is_finished(pc, monkeypatch, done):
    """Ended after the first or the second rename: a whole version is there afterwards."""
    src, helper = damaged(pc)
    active = pc.store.version_dir(A)
    rename, swaps = os.rename, []

    class Killed(BaseException):
        pass

    def until(old, new):
        rename(old, new)
        if active in (Path(old), Path(new)):
            swaps.append(new)
            if len(swaps) == done:
                raise Killed

    with monkeypatch.context() as m:
        m.setattr(os, "rename", until)
        with pytest.raises(Killed):
            pc.install(A, src)
    assert pc.install(A, src)[0] == 0
    assert helper.read_text() == "# helper\n"
    assert [p.name for p in (pc.root / "versions").iterdir()] == [A]


def test_an_active_version_whose_folder_is_gone_is_made_again(pc):
    src = tree(pc.tmp / "src", A)
    assert pc.install(A, src)[0] == 0
    shutil.rmtree(pc.store.version_dir(A))
    assert pc.install(A, src)[0] == 0
    assert pc.store.version_dir(A).is_dir()


def test_managed_install_refuses_the_working_copy_and_odd_arguments(ubuntu):
    (ubuntu.root / "dev").touch()
    assert ubuntu.install(A)[0] == 1 and "--dev" in ubuntu.said
    (ubuntu.root / "dev").unlink()
    src = tree(ubuntu.tmp / "src", A)
    base = ["--platform", "gnome", "--managed"]
    assert install_mod.main([*base, "--tree", str(src), "--sha", "main"]) == 2
    assert install_mod.main(["--platform", "gnome", "--tree", str(src), "--sha", A]) == 2
    with pytest.raises(SystemExit):
        install_mod.main([*base, "--sha", A])
    assert not (ubuntu.root / "versions").exists()


# ---- the standalone life ends ------------------------------------------------------------


def test_the_standalone_updater_does_nothing_once_konfusion_installed(pc):
    pc.standalone(A)
    assert not can_go_back(pc.root, pc.platform)
    assert pc.install(B)[0] == 0
    # Its unit or task may still be there: what it starts is replaced and stands back.
    assert can_go_back(pc.root, pc.platform)

    class NoNetwork(FakeGitHub):
        def latest(self, branch="main"):
            raise AssertionError("no network")

    assert update_once(NoNetwork(latest=C), pc.store, pc.layout, 0) == "managed"
    assert pc.layout.current_commit() == B and pc.pending() == {"sha": B, "from": A}


def test_leftovers_of_the_standalone_updater_go(win):
    win.standalone(A)
    win.store.set_pending(C, A)  # a going back it had not finished
    win.layout.data.mkdir(parents=True, exist_ok=True)
    marker = win.layout.data / "hub-to-start"
    marker.touch()
    note = win.layout.data / "pending-privileged.json"
    note.write_text(json.dumps({"version": A, "changes": ["helper/x.py"]}))
    assert win.install(B)[0] == 0
    assert not marker.exists() and win.pending() == {"sha": B, "from": A}
    assert note.exists()  # its work is not done yet
    src = win.store.version_dir(B)
    for folder in ("helper", "install/windows"):
        shutil.copytree(src / folder, win.layout.program_files / folder)
    assert win.hook("--confirm", B)[0] == 0
    assert not note.exists()


def test_the_admin_note_goes_by_itself_once_the_work_is_done(win):
    win.standalone(A)
    note = win.layout.data / "pending-privileged.json"
    win.layout.request_privileged(win.store.version_dir(A), ["helper/x.py"])
    assert "approve-privileged.ps1" in win.layout.pending_notice()
    win.layout.managed = True
    assert "Konfusion" in win.layout.pending_notice()
    shutil.copytree(win.store.version_dir(A) / "helper", win.layout.program_files / "helper")
    assert win.layout.pending_notice() is None and not note.exists()


def test_a_standalone_install_takes_the_pc_back(ubuntu):
    from test_layouts import version_zip

    assert ubuntu.install(A)[0] == 0
    ubuntu.layout.managed = False
    args = ["--platform", "gnome", "--zip", str(version_zip(ubuntu.tmp, B)), "--sha", B]
    assert install_mod.main(args) == 0
    assert not (ubuntu.root / "managed").exists()
    for script in ("install-user.sh", "windows/install.ps1"):
        assert "managed" in (REPO / "install" / script).read_text(), script


# ---- confirm and go back --------------------------------------------------------------------


def test_rollback_flag_marks_bad_and_activates_previous(pc):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    code, lines = pc.hook("--rollback", B)
    assert code == 0 and len(lines) == 1 and A[:7] in lines[0]
    assert pc.layout.current_commit() == A
    state = pc.store.load()
    assert state["bad"] == [B] and state["pending"] is None and state["current"] == A
    assert not pc.store.version_dir(B).exists()

    # Again (Konfusion repeats what it could not record): nothing more is given up.
    code, lines = pc.hook("--rollback", B)
    assert code == 0 and len(lines) == 1
    assert pc.layout.current_commit() == A and pc.store.load()["bad"] == [B]
    # Konfusion then puts the version before on trial, and confirms it.
    assert pc.hook("--confirm", A)[0] == 0
    # Asked for on purpose, it gets another chance.
    assert pc.install(B)[0] == 0 and pc.store.load()["bad"] == []


def test_rollback_finishes_one_that_was_interrupted(pc, monkeypatch):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    with monkeypatch.context() as m:
        m.setattr(pc.layout, "activate", lambda v: (_ for _ in ()).throw(OSError("in use")))
        code, lines = pc.hook("--rollback", B)
        assert code == 1 and "in use" in lines[-1]
    assert pc.layout.current_commit() == B
    # A newer version installed now goes back to A, not to the one that failed (as Konfusion).
    assert pc.install(C)[0] == 0
    assert pc.pending() == {"sha": C, "from": A}
    assert pc.hook("--rollback", C)[0] == 0
    assert pc.layout.current_commit() == A


def test_rollback_without_a_version_to_go_back_to_changes_nothing(pc):
    assert pc.install(A)[0] == 0
    code, lines = pc.hook("--rollback", A)
    assert code == 1 and len(lines) == 1
    assert pc.layout.current_commit() == A
    assert A not in pc.store.load()["bad"]


def test_going_back_after_an_unconfirmed_version_is_what_konfusion_expects(pc):
    """Konfusion goes back to the version that was installed before, confirmed or not."""
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    assert pc.install(C)[0] == 0
    assert pc.pending() == {"sha": C, "from": B}
    assert pc.hook("--rollback", C)[0] == 0
    assert pc.layout.current_commit() == B


def test_rollback_after_the_confirm_was_not_recorded(pc):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    assert pc.hook("--confirm", B)[0] == 0
    assert pc.hook("--rollback", B)[0] == 0
    assert pc.layout.current_commit() == A


def test_confirm_flag_clears_pending_and_refreshes_stable_copy(pc):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    marker = pc.root / "updater/rgbhub/updater/marker.txt"
    assert pc.hook("--confirm", B)[0] == 0
    state = pc.store.load()
    assert (state["current"], state["previous"], state["pending"]) == (B, A, None)
    assert marker.read_text() == B
    # From now on only a version that was confirmed gets to replace the updater.
    assert pc.install(C)[0] == 0
    assert marker.read_text() == B
    code, lines = pc.hook("--confirm", C)
    assert code == 0 and len(lines) == 1 and C[:7] in lines[0]
    assert marker.read_text() == C
    assert pc.hook("--confirm", C)[0] == 0  # safe to repeat
    code, lines = pc.hook("--confirm", A)  # not what runs
    assert code == 1 and pc.store.load()["current"] == C


def test_a_missing_or_broken_stable_copy_is_made_again(pc):
    assert pc.install(A)[0] == 0
    shutil.rmtree(pc.root / "updater")
    assert pc.install(B)[0] == 0 and can_go_back(pc.root, pc.platform)
    (pc.root / "updater/rgbhub/updater/flow.py").write_text("import nothing_like_this\n")
    assert pc.install(C)[0] == 0 and can_go_back(pc.root, pc.platform)


def test_confirming_an_older_version_keeps_an_updater_that_can_go_back(pc):
    """After going back Konfusion confirms the version before, which may be older than Konfusion."""
    version = pc.standalone(A)
    main = version / "service/rgbhub/updater/__main__.py"
    main.write_text(main.read_text().replace("; {CAN_GO_BACK}", ""))
    assert pc.install(B)[0] == 0
    assert pc.hook("--rollback", B)[0] == 0
    assert pc.hook("--confirm", A)[0] == 0
    assert can_go_back(pc.root, pc.platform)


def test_giving_up_a_version_that_is_not_active_leaves_the_trial_alone(pc):
    pc.standalone(A)
    assert pc.install(B)[0] == 0
    assert pc.hook("--rollback", C)[0] == 0
    assert pc.layout.current_commit() == B and pc.pending() == {"sha": B, "from": A}


def test_going_back_and_confirming_exclude_each_other():
    with pytest.raises(SystemExit):
        cli.main(["--platform", "gnome", "--confirm", "--rollback"])

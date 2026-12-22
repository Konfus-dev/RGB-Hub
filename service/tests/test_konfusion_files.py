# SPDX-License-Identifier: GPL-3.0-or-later
"""What Konfusion reads and runs of RGB Hub: manifests, admin items, signing, scripts.

The root scripts run here as copies in which /etc, /usr/local and the check for
root are replaced, with stand-ins for every program that would change the PC."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

from rgbhub.platforms.linux import openrgb
from rgbhub.updater import UpdateError, manifests
from rgbhub.updater.layouts import windows as win_layout

REPO = Path(__file__).resolve().parents[2]
KONFUSION = REPO / "install" / "konfusion"
WINDOWS = REPO / "install" / "windows"
A = "a" * 40
needs_pwsh = pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed")
ROOTS = {"linux": "/home/me/.local/share/rgbhub", "windows": r"C:\Users\J Ü\AppData\RGB-Hub"}


def code(path):
    """The text without comments (# lines, <# #> blocks, rem lines)."""
    text = re.sub(r"<#.*?#>", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    return "\n".join(x for x in text.splitlines() if not re.match(r"\s*(#|rem\b)", x))


# ---- manifests ------------------------------------------------------------------------


def manifest(platform, name):
    version = REPO  # its templates are in install/konfusion/<platform>
    layout = "gnome" if platform == "linux" else "windows"
    return tomllib.loads(manifests.render(version, ROOTS[platform], layout)[name])


def test_manifest_templates_parse():
    kinds = {"rgbhub": "always", "openrgb-server": "always", "rgbhub-ram": "watch"}
    names = {
        "rgbhub": "RGB Hub",
        "openrgb-server": "OpenRGB server (case lights)",
        "rgbhub-ram": "RGB Hub: RAM lights helper",
    }
    for platform, ids in (("linux", set(kinds)), ("windows", {"rgbhub", "rgbhub-ram"})):
        assert {p.stem for p in (KONFUSION / platform).glob("*.toml")} == ids
        for name in ids:
            text = (KONFUSION / platform / f"{name}.toml").read_text()
            assert "\r" not in text
            data = manifest(platform, name)
            assert (data["id"], data["name"]) == (name, names[name])
            assert data["run"]["kind"] == kinds[name]
            assert data["dir"] and "@ROOT@" not in str(data)

    hub = manifest("linux", "rgbhub")
    root = ROOTS["linux"]
    assert hub["dir"] == f"{root}/current"
    assert hub["run"]["command"]["linux"] == [f"{root}/current/.venv/bin/python", "-m", "rgbhub"]
    win = manifest("windows", "rgbhub")
    root = ROOTS["windows"]
    assert win["dir"] == root
    assert win["run"]["command"]["windows"] == [
        rf"{root}\python\pythonw.exe", "launcher.py", "--once",
    ]  # fmt: skip
    for data in (hub, win):
        assert data["page"] == "frontends/web/index.html"
        assert data["steps"] == ["rgbhub"] and data["admin_item"] == "rgbhub/setup"
        assert data["settings"]["schema"] == "frontends/web/settings-schema.json"
        assert data["files"]["picture_keys"] == [
            "lcd-image", "auto-idle-image", "lcd-recent-images",
        ]  # fmt: skip
        assert data["update"]["allowed_signers"] == "install/konfusion/allowed_signers"
        assert data["update"]["signing_start"] == "install/konfusion/signing-start"
    # The stable copy goes back and confirms: a version that is broken cannot be asked to.
    stable = f"{ROOTS['linux']}/updater/run.py"
    for what in ("confirm", "rollback"):
        assert hub["update"][what]["linux"] == [
            "/usr/bin/python3", "-I", stable, "--platform", "gnome", f"--{what}",
        ]  # fmt: skip
        assert win["update"][what]["windows"] == [
            rf"{root}\python\python.exe", "-I", rf"{root}\updater\run.py",
            "--platform", "windows", f"--{what}",
        ]  # fmt: skip

    server = manifest("linux", "openrgb-server")
    assert server["run"]["command"]["linux"][1:] == [
        "-m", "rgbhub.platforms.linux.openrgb", "--run",
    ]  # fmt: skip
    for platform, watched in (
        ("linux", "system:rgbhub-ram.socket"),
        ("windows", r"task:\RGB-Hub RAM"),
    ):
        ram = manifest(platform, "rgbhub-ram")
        assert ram["run"]["watch"][platform] == watched and ram["run"]["interval"] == 300
        (action,) = ram["actions"]
        assert (action["id"], action["admin"], action["item"]) == (
            "restart", True, "rgbhub/ram-restart",
        )  # fmt: skip


def test_a_root_with_an_apostrophe_still_makes_a_manifest(tmp_path):
    root = r"C:\Users\O'Brien\AppData\RGB-Hub"
    data = tomllib.loads(manifests.render(REPO, root, "windows")["rgbhub"])
    assert data["dir"] == root
    assert data["run"]["command"]["windows"][0] == root + r"\python\pythonw.exe"


def test_a_broken_template_is_refused_and_a_version_without_any_is_fine(tmp_path):
    assert manifests.render(tmp_path, "/r", "gnome") == {}
    folder = tmp_path / "install/konfusion/linux"
    folder.mkdir(parents=True)
    for text in ("id = ", "dir = '@OTHER@'\n"):
        (folder / "rgbhub.toml").write_text(text)
        with pytest.raises(UpdateError):
            manifests.render(tmp_path, "/r", "gnome")


# ---- admin items ------------------------------------------------------------------------

IDS = {
    "linux": ["setup", "refresh", "ram-restart", "remove"],
    "windows": ["setup", "refresh", "retire-tasks", "ram-restart", "remove"],
}


def catalog(platform):
    return json.loads((KONFUSION / f"admin-items.{platform}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_catalog_files_valid(platform):
    items = catalog(platform)
    assert [i["id"] for i in items] == [f"rgbhub/{name}" for name in IDS[platform]]
    for item in items:
        assert item["title"].startswith("RGB Hub: ") and len(item["title"]) > 20
        assert item["kind"] in ("script", "argv") and "step" not in item
        assert set(item) <= {"id", "title", "kind", item["kind"], "note", "timeout"}
        if item["kind"] == "script":
            assert re.fullmatch(r"[A-Za-z0-9_./-]+", item["script"])
            assert (REPO / item["script"]).is_file(), item["script"]
        else:
            assert "/" not in item["argv"][0] and all(item["argv"])
    if platform == "linux":
        restart = next(i for i in items if i["id"] == "rgbhub/ram-restart")
        assert restart["argv"] == ["systemctl", "restart", "rgbhub-ram.socket"]


def test_the_ram_helper_can_be_restarted_through_its_socket():
    """systemd does not restart a socket whose service runs, unless the service goes along."""
    lines = (REPO / "systemd/rgbhub-ram.service").read_text().splitlines()
    assert "PartOf=rgbhub-ram.socket" in lines


# ---- signing ----------------------------------------------------------------------------


def test_signers_file_matches_pinned_format():
    lines = (KONFUSION / "allowed_signers").read_text().splitlines()
    lines = [x for x in lines if x.strip() and not x.startswith("#")]
    assert lines
    for line in lines:
        assert re.fullmatch(
            r'[^\s"]+@[^\s"]+ namespaces="git" ssh-ed25519 [A-Za-z0-9+/]{68}(=|==)?( .*)?', line
        )
    start = (KONFUSION / "signing-start").read_text()
    assert start.strip() == "6dc395052c45630a14b81b9b36a709cb763ffb75"


# ---- nothing waits, nothing shows a window -------------------------------------------------


def test_managed_windows_scripts_never_wait_for_a_key():
    files = [p for d in (KONFUSION, WINDOWS) for p in d.rglob("*") if p.is_file()]
    assert len(files) > 20
    for path in files:
        found = re.search(r"(?i)Read-Host|\bpause\b|ReadKey|-NoExit|Get-Credential", code(path))
        assert not found, f"{path.name}: {found[0]}"
        for line in code(path).splitlines():
            if "powershell.exe" in line and "-File" in line:
                assert "-NonInteractive" in line, f"{path.name}: {line}"
            if "-Verb RunAs" in line or "RunAs -Wait" in line:
                assert "Hidden" in line, f"{path.name}: {line}"


MANAGED = sorted(WINDOWS.glob("konfusion-*.ps1"))


def test_managed_scripts_never_ask_for_rights():
    assert [p.stem for p in MANAGED] == [
        f"konfusion-{x}"
        for x in ("install", "ram-restart", "refresh", "remove", "retire-tasks", "setup")
    ]
    for path in [*MANAGED, *KONFUSION.glob("*.py"), *KONFUSION.glob("*.sh")]:
        lines = [x for x in code(path).splitlines() if "echo" not in x]
        found = re.search(r"RunAs|pkexec|\bsudo\b|schtasks|Start-Process", "\n".join(lines))
        assert not found, path


def test_konfusions_own_scripts_are_not_installed_as_admin_parts():
    """They run only from the tree Konfusion verified."""
    from test_windows_install import verify

    names = {n.rsplit("/", 1)[1] for n in verify.privileged_files(REPO)}
    assert "finish-setup.ps1" in names and not [n for n in names if n.startswith("konfusion-")]
    layout = win_layout.WindowsLayout(REPO, program_files=REPO / "no such", data=REPO / "none")
    theirs = {n.rsplit("/", 1)[1] for n in layout.privileged_changes(None, REPO)}
    assert theirs == names


# ---- root scripts, on copies -----------------------------------------------------------------

STUBS = (
    "systemctl", "udevadm", "apt-get", "modprobe", "setfacl", "gnome-extensions", "sudo", "pkexec",
)  # fmt: skip


@pytest.fixture
def pc(tmp_path):
    """A copy of the scripts that acts on `tmp_path`/sys, and a way to run one."""
    tree, system, bin_dir = tmp_path / "the tree", tmp_path / "sys", tmp_path / "bin"
    for folder in ("install", "helper", "systemd"):
        shutil.copytree(REPO / folder, tree / folder)
    for folder in (
        "etc/udev/rules.d", "etc/modules-load.d", "etc/systemd/system", "usr/local/lib", "sysfs",
    ):  # fmt: skip
        (system / folder).mkdir(parents=True)
    for path in (tree / "install").rglob("*.sh"):
        text = path.read_text()
        for folder in ("/etc/", "/usr/local/"):
            text = text.replace(folder, f"{system}{folder}")
        text = text.replace("/sys/class/", f"{system}/sysfs/").replace("$EUID -ne 0", "0 -ne 0")
        path.write_text(text.replace(" -o root -g root", ""))
    bin_dir.mkdir()
    log = tmp_path / "calls"
    log.touch()
    for name in STUBS:
        (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n')
        (bin_dir / name).chmod(0o755)
    (bin_dir / "id").write_text("#!/bin/sh\necho 1000\n")
    (bin_dir / "id").chmod(0o755)

    def run(script, *args, **env):
        base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "C.UTF-8"}
        done = subprocess.run(
            ["bash", str(tree / script), *args],
            env=base | {k: v for k, v in env.items() if v is not None},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tree,
        )
        calls = log.read_text().splitlines()
        log.write_text("")
        return done, calls

    run.system, run.bin = system, bin_dir
    return run


ELEVATED = {"KONFUSION_ELEVATED": "1", "KONFUSION_USER": "owner"}


def test_setup_sh_reads_konfusion_user(pc):
    done, _ = pc("install/setup.sh", "--no-apt", KONFUSION_USER="owner")
    assert done.returncode == 0, done.stderr
    socket = (pc.system / "etc/systemd/system/rgbhub-ram.socket").read_text()
    assert "SocketUser=owner\n" in socket
    # sudo's own word comes first; without any user, or with an odd name, nothing is done.
    pc("install/setup.sh", "--no-apt", KONFUSION_USER="owner", SUDO_USER="other")
    socket = (pc.system / "etc/systemd/system/rgbhub-ram.socket").read_text()
    assert "SocketUser=other\n" in socket
    for user in (None, "root", "a/b", "x;y"):
        done, calls = pc("install/setup.sh", "--no-apt", KONFUSION_USER=user)
        assert done.returncode == 1 and calls == [], user


def test_root_setup_installs_with_apt_and_refresh_without(pc):
    done, calls = pc("install/konfusion/root-setup.sh", **ELEVATED)
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c for c in calls if c.startswith("apt-get install -y openrgb")]
    helper = pc.system / "usr/local/lib/rgbhub/rgbhub_ram_helper.py"
    assert helper.read_bytes() == (REPO / "helper/rgbhub_ram_helper.py").read_bytes()
    steps = re.findall(r"^PROGRESS: (\d+)\|(.+)$", done.stdout, re.MULTILINE)
    numbers = [int(n) for n, _ in steps]
    assert len(steps) > 4 and numbers == sorted(numbers) and numbers[-1] <= 100
    helper.write_text("# older\n")
    done, calls = pc("install/konfusion/root-refresh.sh", **ELEVATED)
    assert done.returncode == 0 and not [c for c in calls if c.startswith("apt-get")]
    assert helper.read_bytes() == (REPO / "helper/rgbhub_ram_helper.py").read_bytes()
    assert not [c for c in calls if c.startswith(("sudo", "pkexec"))]


def test_a_failing_root_setup_fails_its_item(pc):
    (pc.bin / "apt-get").write_text("#!/bin/sh\necho 'no network' >&2\nexit 100\n")
    done, _ = pc("install/konfusion/root-setup.sh", **ELEVATED)
    assert done.returncode != 0 and "no network" in done.stdout + done.stderr


@pytest.mark.parametrize("name", ["root-setup.sh", "root-refresh.sh", "root-remove.sh"])
def test_root_scripts_run_only_for_konfusion(pc, name):
    done, calls = pc(f"install/konfusion/{name}", KONFUSION_USER="owner")
    assert done.returncode == 2 and calls == []


def test_root_remove_takes_the_root_side_away_and_can_be_repeated(pc):
    pc("install/konfusion/root-setup.sh", **ELEVATED)
    other = pc.system / "etc/udev/rules.d/60-other.rules"
    other.write_text("not ours\n")
    done, calls = pc("install/konfusion/root-remove.sh", **ELEVATED)
    assert done.returncode == 0, done.stderr
    left = sorted(p.relative_to(pc.system).as_posix() for p in pc.system.rglob("*") if p.is_file())
    module, *left = left  # the one OpenRGB and monitor brightness need
    assert module.startswith("etc/modules-load.d/") and "rgbhub" not in module
    assert left == [
        "etc/udev/rules.d/60-other.rules",
        "etc/udev/rules.d/71-rgbhub-ram-bus-lock.rules",  # keeps the RAM's bus safe
    ]
    assert "systemctl disable --now rgbhub-ram.socket rgbhub-ram.service" in calls
    assert "systemctl daemon-reload" in calls
    assert pc("install/konfusion/root-remove.sh", **ELEVATED)[0].returncode == 0


def test_root_scripts_take_nothing_from_the_users_folders():
    for path in [*KONFUSION.glob("root-*.sh"), REPO / "install/setup.sh"]:
        text = code(path)
        found = re.search(r"\$\{?HOME|~/|KONFUSION_USER_HOME|\.venv|versions/|/home/", text)
        assert not found, path


# ---- the elevated PowerShell scripts ------------------------------------------------------------


def pwsh(script, stubs, tmp_path, **env):
    """Run a script with PowerShell functions in place of Windows' commands."""
    run = f"& '{WINDOWS / script}'; exit $LASTEXITCODE"
    command = f"$ErrorActionPreference = 'Stop'; {stubs}; {run}"
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "ProgramFiles": str(tmp_path / "PF"), **env},
        capture_output=True,
        text=True,
        timeout=120,
    )


TASKS = r"""
$global:Tasks = @{{ {tasks} }}
function Get-ScheduledTask {{ param($TaskName, $TaskPath, $ErrorAction)
    if ($global:Tasks.ContainsKey($TaskName)) {{
        [pscustomobject]@{{ TaskName = $TaskName; State = $global:Tasks[$TaskName] }} }} }}
function Stop-ScheduledTask {{ param($TaskName, $TaskPath, $ErrorAction)
    Write-Host "stop $TaskName"
    if ($global:Tasks.ContainsKey($TaskName)) {{ $global:Tasks[$TaskName] = 'Ready' }} }}
function Start-ScheduledTask {{ param($TaskName, $TaskPath, $ErrorAction)
    Write-Host "start $TaskName"; $global:Tasks[$TaskName] = 'Running' }}
function Unregister-ScheduledTask {{ param($TaskName, $TaskPath, [switch]$Confirm, $ErrorAction)
    Write-Host "unregister $TaskName"; $global:Tasks.Remove($TaskName) }}
function Start-Sleep {{ }}
"""


def tasks(*names):
    return TASKS.format(tasks="; ".join(f"'{n}' = 'Running'" for n in names))


@needs_pwsh
def test_retire_tasks_removes_the_two_standalone_tasks_only(tmp_path):
    stubs = tasks("RGB-Hub", "RGB-Hub update", "RGB-Hub RAM")
    done = pwsh("konfusion-retire-tasks.ps1", stubs, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    gone = re.findall(r"^unregister (.*)$", done.stdout, re.MULTILINE)
    assert sorted(gone) == ["RGB-Hub", "RGB-Hub update"]
    assert "stop RGB-Hub RAM" not in done.stdout
    assert pwsh("konfusion-retire-tasks.ps1", tasks("RGB-Hub RAM"), tmp_path).returncode == 0
    stuck = stubs + "\nfunction Unregister-ScheduledTask { }"
    assert pwsh("konfusion-retire-tasks.ps1", stuck, tmp_path).returncode == 1


@needs_pwsh
def test_ram_restart_restarts_the_ram_task_only(tmp_path):
    done = pwsh("konfusion-ram-restart.ps1", tasks("RGB-Hub", "RGB-Hub RAM"), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    acts = re.findall(r"^(?:stop|start|unregister) .*$", done.stdout, re.MULTILINE)
    assert acts == ["stop RGB-Hub RAM", "start RGB-Hub RAM"]
    done = pwsh("konfusion-ram-restart.ps1", tasks("RGB-Hub"), tmp_path)
    assert done.returncode == 1 and "RGB-Hub RAM" in done.stdout + done.stderr


def ps_function(name, script="finish-setup.ps1"):
    text = (WINDOWS / script).read_text()
    start = text.index(f"function {name}")
    return text[start : text.index("\n}\n", start) + 3]


def test_managed_setup_registers_only_the_ram_task_and_trusts_only_its_own_tree():
    text = (WINDOWS / "finish-setup.ps1").read_text()
    register = ps_function("Register-Tasks")
    head, _, rest = register.partition("if (-not $Managed) {")
    assert "Register-ScheduledTask" not in head
    assert re.findall(r"-TaskName '([^']+)'", rest) == ["RGB-Hub", "RGB-Hub update", "RGB-Hub RAM"]
    inside = rest[: rest.index("\n    }\n")]
    assert "'RGB-Hub'" in inside and "'RGB-Hub update'" in inside and "RGB-Hub RAM" not in inside
    managed = ps_function("Install-Managed")
    assert "$PSScriptRoot" in managed
    for users in ("$AppRoot", "$UserHome", "$Data", "$Local", "$From", "verify_update.py --from"):
        assert users not in managed, users
    # The managed branch is over before anything of the owner's profile is written.
    main = text[text.index("try {\n    if (-not (Test-Admin))") :]
    branch = main[main.index("if ($Managed) {") :]
    branch = branch[: branch.index("exit 0")]
    assert "Install-Managed" in branch and "Register-Tasks" in branch
    writes = main.index("New-Item -ItemType Directory -Force -Path $Data")
    assert main.index("if ($Managed) {") < writes
    for users in ("Reset-OwnerFolder", "New-RamKey", "$Startup", "'RGB-Hub update'", "$Roaming"):
        assert users not in branch, users


def test_konfusions_setup_items_run_the_trees_finish_setup():
    setup = code(WINDOWS / "konfusion-setup.ps1")
    refresh = code(WINDOWS / "konfusion-refresh.ps1")
    assert "$PSScriptRoot\\finish-setup.ps1" in setup and "-FirstInstall -Managed" in setup
    assert "$PSScriptRoot\\finish-setup.ps1" in refresh and "-HelperOnly -Managed" in refresh
    remove = code(WINDOWS / "konfusion-remove.ps1")
    assert "$PSScriptRoot\\uninstall.ps1" in remove and "-Managed" in remove


@needs_pwsh
def test_managed_admin_parts_come_from_the_tree_and_the_helper_goes_last(tmp_path):
    program = tmp_path / "Program Files" / "RGB-Hub"
    tree = tmp_path / "tree"
    for folder in ("helper", "install/windows"):
        shutil.copytree(REPO / folder, tree / folder)
    zip_path = tmp_path / "python.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("pythonw.exe", "python.org's")
        zf.writestr("python313._pth", "python313.zip\r\n.\r\n#import site\r\n")
    pins = json.loads((WINDOWS / "pins.json").read_text())
    pins["python"]["sha256"] = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (tree / "install/windows/pins.json").write_text(json.dumps(pins))
    names = ("Test-Reparse", "Assert-NoReparse", "Expand-Python", "Install-Managed")
    body = "".join(ps_function(n) for n in names)
    body = body.replace("$PSScriptRoot", "$ScriptsFolder")

    def run(download):
        command = (
            "$ErrorActionPreference = 'Stop'; $PSStyle.OutputRendering = 'PlainText'; "
            "function Say($t) { Write-Host $t }; function Stop-ScheduledTask { }; "
            f"$ScriptsFolder = '{tree}/install/windows'; $Program = '{program}'; "
            f"$PythonNote = 'rgbhub-python.txt'; {body}; "
            f"function Invoke-WebRequest {{ param($Uri, $OutFile, [switch]$UseBasicParsing) "
            f"Write-Host 'download'; {download} }}; Install-Managed"
        )
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=120,
        )

    # A download that is not python.org's: nothing of it is unpacked, no helper installed.
    done = run("Set-Content -LiteralPath $OutFile -Value 'evil'")
    assert done.returncode != 0 and "checksum" in done.stdout + done.stderr
    assert not (program / "helper").exists() and not (program / "python").exists()
    good = f"Copy-Item '{zip_path}' $OutFile"
    done = run(good)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (program / "python/pythonw.exe").read_text() == "python.org's"
    layout = win_layout.WindowsLayout(
        tmp_path, program_files=program, data=tmp_path / "d", run=lambda *a, **k: None
    )
    assert layout.privileged_changes(None, tree) == []  # so nothing asks again
    assert not (program / "install/windows/konfusion-setup.ps1").exists()
    # A refresh with the same Python downloads nothing.
    (program / "helper/rgbhub_ram_helper.py").write_text("# older\n")
    done = run("throw 'no network'")
    assert done.returncode == 0 and "download" not in done.stdout
    assert layout.privileged_changes(None, tree) == []


def test_managed_installer_for_windows_uses_the_tree_and_the_pins():
    text = code(WINDOWS / "konfusion-install.ps1")
    assert '. "$PSScriptRoot\\install.ps1"' in text and "pins.json" in text
    assert "--managed --tree" in text and "$env:KONFUSION_COMMIT" in text
    assert "UTF8" in text  # what Konfusion reads it as
    assert "settings.json" not in text and "github" not in text.lower()
    assert "WriteAllBytes" in text and "ram-key" in text


@needs_pwsh
def test_managed_installer_for_windows_runs_the_trees_code(tmp_path):
    """With stand-ins for Python (a script) and Windows; paths with a space and an umlaut."""
    tree = tmp_path / "the tree"
    shutil.copytree(WINDOWS, tree / "install/windows")
    local = tmp_path / "J Ü" / "Local"
    root = local / "Programs/RGB-Hub"
    (root / "python").mkdir(parents=True)
    log = tmp_path / "calls"
    for name in ("python.exe", "pythonw.exe"):
        (root / "python" / name).write_text(
            f'#!/bin/sh\n[ "$3" = "import ssl, zipfile" ] && exit 0\n'
            f'shift 3; printf "%s\\n" "$@" >> "{log}"\nexit 3\n'
        )
        (root / "python" / name).chmod(0o755)
    (root / "pip.whl").write_text("pip")
    pins = json.loads((WINDOWS / "pins.json").read_text())
    pins["pip"]["sha256"] = hashlib.sha256(b"pip").hexdigest()
    (tree / "install/windows/pins.json").write_text(json.dumps(pins))

    def run(maker="HP", commit=A):
        script = tree / "install/windows/konfusion-install.ps1"
        command = (
            f"function Get-CimInstance {{ @{{ Manufacturer = '{maker}'; Model = 'OMEN' }} }}; "
            "function Invoke-WebRequest { throw 'no network' }; "
            f"& '{script}'; exit $LASTEXITCODE"
        )
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
            env={**os.environ, "LOCALAPPDATA": str(local), "KONFUSION_COMMIT": commit},
            capture_output=True,
            text=True,
            timeout=120,
        )

    done = run()
    assert done.returncode == 3, done.stdout + done.stderr  # its exit code is Python's
    said = log.read_text().replace("\\", "/").splitlines()
    assert said == [
        f"{tree}/service", "--platform", "windows", "--managed", "--tree", str(tree),
        "--sha", A, "--root", str(root),
    ]  # fmt: skip
    key = local / "rgbhub/ram-key"
    first = key.read_bytes()
    assert len(first) == 32 and run().returncode == 3 and key.read_bytes() == first
    log.unlink()
    for bad in (run(maker="QEMU"), run(commit="main")):
        assert bad.returncode == 1 and "was not installed" in bad.stdout
    (root / "python/pythonw.exe").unlink()  # no Python, and none to be had
    done = run()
    assert done.returncode == 1 and "no network" in done.stdout
    assert not log.exists()


# ---- the Ubuntu installer and OpenRGB ----------------------------------------------------------


def test_install_py_runs_the_trees_own_updater(tmp_path):
    """Started as Konfusion does, from a tree with a stand-in for the updater's installer."""
    tree = tmp_path / "tree"
    shutil.copytree(KONFUSION, tree / "install/konfusion")
    package = tree / "service/rgbhub/updater"
    package.mkdir(parents=True)
    (tree / "service/rgbhub/__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "install.py").write_text(
        "def main(argv):\n    print('ü', argv)\n    return 7\n", encoding="utf-8"
    )
    command = [sys.executable, "-I", "install/konfusion/install.py"]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "C", "KONFUSION_COMMIT": A}
    done = subprocess.run(command, cwd=tree, env=env, capture_output=True, timeout=60)
    out = done.stdout.decode("utf-8")
    assert done.returncode == 7, done.stderr
    expected = ["--platform", "gnome", "--managed", "--tree", str(tree), "--sha", A]
    assert out.strip() == f"ü {expected}"
    assert not list(tree.rglob("__pycache__"))
    del env["KONFUSION_COMMIT"]
    done = subprocess.run(command, cwd=tree, env=env, capture_output=True, timeout=60)
    assert done.returncode == 2


def test_openrgb_run_does_checks_then_execs(tmp_path, monkeypatch, capsys):
    folder = tmp_path / ".config/rgbhub/openrgb"
    seed = tmp_path / ".config/OpenRGB/OpenRGB.json"
    seed.parent.mkdir(parents=True)
    names = {f"Detector {i}": True for i in range(200)}
    seed.write_text(json.dumps({"Detectors": {"detectors": names}}))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    program = tmp_path / "openrgb"
    program.write_text("one")
    program.chmod(0o755)
    monkeypatch.setattr(openrgb, "PROGRAM", str(program))
    started = []
    monkeypatch.setattr(openrgb.os, "execv", lambda path, args: started.append((path, args)))

    # Never set up: not started, and what to do is said.
    assert openrgb.run() != 0 and started == []
    said = capsys.readouterr().err
    assert "openrgb-detector-scan.sh" in said and "install-user.sh" not in said

    openrgb.record_program(folder, str(program))
    openrgb.run()
    assert started == [
        (
            str(program),
            [
                str(program), "--server", "--server-host", "127.0.0.1",
                "--noautoconnect", "--config", str(folder),
            ],
        )
    ]  # fmt: skip
    detectors = json.loads((folder / "OpenRGB.json").read_text())["Detectors"]["detectors"]
    assert len(detectors) > 200 and [n for n, on in detectors.items() if on] == ["HP Omen 30L"]

    program.write_text("a newer one")
    started.clear()
    assert openrgb.run() != 0 and started == []

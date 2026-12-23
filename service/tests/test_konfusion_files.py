# SPDX-License-Identifier: GPL-3.0-or-later
"""What Konfusion reads and runs of RGB Hub: manifests, admin items, signing, scripts.

The root scripts run here as copies in which /etc, /usr/local and the check for
root are replaced, with stand-ins for every program that would change the PC."""

import hashlib
import json
import os
import pty
import re
import shlex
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


def ps_function(name, script="finish-setup.ps1"):
    text = (WINDOWS / script).read_text()
    start = text.index(f"function {name}")
    return text[start : text.index("\n}\n", start) + 3]


# What Konfusion's admin helper sets for an item on Windows, and nothing else: it clears the
# rest (Get-KonfusionItemEnv in the toolset's Windows/admin/konfusion-admin.ps1). So there is
# no SystemDrive, HOMEDRIVE, USERNAME or PUBLIC.
RUNNER_ENV = """PATH PSModulePath LANG KONFUSION_ELEVATED TEMP TMP TMPDIR HOME USERPROFILE APPDATA
LOCALAPPDATA KONFUSION_USER KONFUSION_USER_SID KONFUSION_USER_PROFILE SystemRoot windir ComSpec
PATHEXT ProgramFiles ProgramW6432 ProgramFiles(x86) CommonProgramFiles ProgramData ALLUSERSPROFILE
OS NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE COMPUTERNAME KONFUSION_SOURCE""".split()
SID = "S-1-5-21-1-2-3-1001"
OURS = "RGB-Hub", "RGB-Hub update", "RGB-Hub RAM"
SERVICES = ("HPOmenCap", "HPOmenCustomCapDriver")

# Windows' commands. What would change the PC is only noted, a line each.
WINDOWS_COMMANDS = r"""
$ErrorActionPreference = 'Stop'
$PSStyle.OutputRendering = 'PlainText'
$global:Tasks = @{{ {tasks} }}
$global:Stuck = ${stuck}
$global:Process = ${process}
function global:Note($Text) {{ Add-Content -LiteralPath '{calls}' -Value $Text }}
function Get-ScheduledTask {{ param($TaskName, $ErrorAction)
    if ($global:Tasks.ContainsKey($TaskName)) {{
        [pscustomobject]@{{ TaskName = $TaskName; State = $global:Tasks[$TaskName] }} }} }}
function Stop-ScheduledTask {{ param($TaskName, $ErrorAction)
    Note "stop $TaskName"
    if ($global:Tasks.ContainsKey($TaskName) -and -not $global:Stuck) {{
        $global:Tasks[$TaskName] = 'Ready' }} }}
function Start-ScheduledTask {{ param($TaskName, $ErrorAction)
    Note "start $TaskName"; $global:Tasks[$TaskName] = 'Running' }}
function Unregister-ScheduledTask {{ param($TaskName, [switch]$Confirm, $ErrorAction)
    Note "unregister $TaskName"; $global:Tasks.Remove($TaskName) }}
function Register-ScheduledTask {{
    param($TaskName, $Action, $Trigger, $Principal, $Settings, $Description, [switch]$Force)
    Note "register $TaskName|$($Principal.UserId)|$($Action.Execute) $($Action.Argument)"
    if (-not $global:Tasks.ContainsKey($TaskName)) {{ $global:Tasks[$TaskName] = 'Ready' }} }}
function New-ScheduledTaskTrigger {{ @{{ }} }}
function New-ScheduledTaskSettingsSet {{ @{{ }} }}
function New-ScheduledTaskPrincipal {{ param($UserId, $LogonType, $RunLevel)
    @{{ UserId = $UserId }} }}
function New-ScheduledTaskAction {{ param($Execute, $Argument, $WorkingDirectory)
    @{{ Execute = $Execute; Argument = $Argument }} }}
function Start-Sleep {{ }}
function Get-CimInstance {{ param($ClassName)
    if ($ClassName -eq 'Win32_ComputerSystem') {{
        return @{{ Manufacturer = '{maker}'; Model = 'OMEN' }} }}
    if ($ClassName -ne 'Win32_Process') {{ throw "asked for $ClassName" }}
    if ($global:Process) {{
        [pscustomobject]@{{ Name = 'pythonw.exe'; ProcessId = 77
            ExecutablePath = "$env:ProgramFiles/RGB-Hub\python\pythonw.exe" }} }}
    [pscustomobject]@{{ Name = 'pythonw.exe'; ProcessId = 78
        ExecutablePath = "$env:KONFUSION_USER_PROFILE" +
            "\AppData\Local\Programs\RGB-Hub\python\pythonw.exe" }} }}
function Stop-Process {{ param($Id, [switch]$Force, $ErrorAction) Note "end process $Id" }}
function icacls.exe {{ Note "icacls $args"; $global:LASTEXITCODE = 0 }}
function sc.exe {{ Note "sc $args"; $global:LASTEXITCODE = 0 }}
function Get-AppxPackage {{ param([switch]$AllUsers, $Name) @{{ PackageFullName = "$Name-1" }} }}
function Get-AppxProvisionedPackage {{ param([switch]$Online)
    @{{ DisplayName = 'AD2F1837.OMENCommandCenter'; PackageName = 'omen-p' }} }}
function Remove-AppxPackage {{ param($Package, [switch]$AllUsers) Note "remove $Package" }}
function Remove-AppxProvisionedPackage {{ param([switch]$Online, $PackageName)
    Note "remove $PackageName" }}
function Get-ItemProperty {{ [pscustomobject]@{{ Start = 2; DelayedAutostart = 1 }} }}
function Invoke-WebRequest {{ param($Uri, $OutFile, [switch]$UseBasicParsing)
    Note "download $Uri"; Copy-Item -LiteralPath '{python}' -Destination $OutFile }}
New-PSDrive -Name HKLM -PSProvider FileSystem -Root '{registry}' -Scope Global | Out-Null
& '{script}' -UserSid '{sid}'
exit $LASTEXITCODE
"""
# Linux' PowerShell knows no accounts: these are given, in the copies that run here.
ACCOUNTS = {
    "New-Object Security.Principal.WindowsPrincipal("
    "[Security.Principal.WindowsIdentity]::GetCurrent())": (
        "[pscustomobject]@{} | Add-Member -PassThru ScriptMethod IsInRole { $true }"
    ),
    "New-Object Security.Principal.SecurityIdentifier($found.SID)": (
        "[pscustomobject]@{} | Add-Member -PassThru ScriptMethod Translate "
        '{ @{ Value = "account of $env:KONFUSION_USER_SID" } }'
    ),
}


class WindowsPc:
    """The verified tree, a Program Files and an owner's folder, and one admin item run as
    Konfusion's admin helper runs it: its arguments, its environment, nothing to answer."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.tree = tmp_path / "admin/trees/rgb hub"
        for folder in ("helper", "install/windows"):
            shutil.copytree(REPO / folder, self.tree / folder)
        for path in (self.tree / "install/windows").glob("*.ps1"):
            text = path.read_text()
            for real, given in ACCOUNTS.items():
                text = text.replace(real, given)
            path.write_text(text)
        self.python = tmp_path / "python.zip"
        with zipfile.ZipFile(self.python, "w") as zf:
            zf.writestr("pythonw.exe", "python.org's")
            zf.writestr("python313._pth", "python313.zip\r\n.\r\n#import site\r\n")
        pins = json.loads((WINDOWS / "pins.json").read_text())
        pins["python"]["sha256"] = hashlib.sha256(self.python.read_bytes()).hexdigest()
        self.url = pins["python"]["url"]
        (self.tree / "install/windows/pins.json").write_text(json.dumps(pins))
        self.program = tmp_path / "Program Files/RGB-Hub"
        self.program.parent.mkdir()
        self.profile = tmp_path / "Users/J Ü"
        for name in ("Local/Programs/RGB-Hub/current.txt", "Local/rgbhub/ram-key"):
            (self.profile / "AppData" / name).parent.mkdir(parents=True)
            (self.profile / "AppData" / name).write_text("the owner's")
        for name in SERVICES:
            folder = tmp_path / "registry/SYSTEM/CurrentControlSet/Services" / name
            folder.mkdir(parents=True)
        for name in ("work", "home"):
            (tmp_path / "admin" / name).mkdir()
        self.tasks = {}

    def env(self):
        given = {
            "PATH": "/usr/bin:/bin",
            "PSModulePath": "",
            "LANG": "C.UTF-8",
            "KONFUSION_ELEVATED": "1",
            "KONFUSION_USER": "J Ü",
            "KONFUSION_USER_SID": SID,
            "KONFUSION_USER_PROFILE": str(self.profile),
            "KONFUSION_SOURCE": "rgbhub",
            "ProgramFiles": str(self.program.parent),
            "OS": "Windows_NT",
        }
        home = self.tmp / "admin/home"
        given |= dict.fromkeys(("HOME", "USERPROFILE"), str(home))
        given |= dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(self.tmp / "admin/work"))
        given |= {"APPDATA": f"{home}/AppData/Roaming", "LOCALAPPDATA": f"{home}/AppData/Local"}
        return {name: given.get(name, f"/not used/{name}") for name in RUNNER_ENV}

    def item(self, name, stuck=False, process=False, maker="HP", **env):
        """-> (exit code, what it said, what it did)"""
        calls = self.tmp / "calls"
        calls.write_text("")
        running = self.tmp / "run.ps1"
        running.write_text(
            WINDOWS_COMMANDS.format(
                tasks="; ".join(f"'{n}' = '{state}'" for n, state in self.tasks.items()),
                stuck=str(stuck).lower(),
                process=str(stuck or process).lower(),
                calls=calls,
                maker=maker,
                python=self.python,
                registry=self.tmp / "registry",
                script=self.tree / f"install/windows/konfusion-{name}.ps1",
                sid=SID,
            )
        )
        before = self.files(self.profile)
        done = subprocess.run(
            [shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-File", str(running)],
            cwd=self.tree,
            env=self.env() | env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        # Nothing is ever written with full rights where the owner could have put a link.
        assert self.files(self.profile) == before
        return done.returncode, done.stdout + done.stderr, calls.read_text().splitlines()

    @staticmethod
    def files(folder):
        return {
            p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*"))
            if p.is_file()
        }


def of(verb, did):
    return [x for x in did if x.startswith(f"{verb} ")]


@pytest.fixture
def windows_pc(tmp_path):
    return WindowsPc(tmp_path)


@needs_pwsh
def test_windows_setup_item_installs_only_what_needs_admin_rights(windows_pc):
    pc = windows_pc
    code, said, did = pc.item("setup")
    assert code == 0, said
    python = f"{pc.program}\\python\\pythonw.exe -I"
    helper = f'"{pc.program}\\helper\\rgbhub_ram_helper_windows.py"'
    # The RAM helper's task and no other: Konfusion starts and updates the hub itself.
    assert len(of("register", did)) == 1
    assert of("register", did)[0].startswith(
        f"register RGB-Hub RAM|account of {SID}|{python} {helper}"
    )
    assert of("start", did) == ["start RGB-Hub RAM"]
    assert of("download", did) == [f"download {pc.url}"]
    assert (pc.program / "python/pythonw.exe").read_text() == "python.org's"
    installed = pc.files(pc.program)
    helper_files = {f"helper/{p.name}" for p in (REPO / "helper").glob("*.py")}
    assert helper_files <= set(installed)
    for name in helper_files | {"install/windows/finish-setup.ps1"}:
        assert installed[name] == (pc.tree / name).read_bytes()
    # What it runs later is all there, and what only Konfusion runs is not.
    assert "install/windows/ram-task.ps1" in installed
    assert not [n for n in installed if "konfusion-" in n or n.endswith("/install.ps1")]
    assert "remove AD2F1837.OMENCommandCenter-1" in did and "remove omen-p" in did
    for service in SERVICES:
        assert f"sc config {service} start= disabled" in did
    assert set(json.loads(installed["disabled-services.json"])) == set(SERVICES)


@needs_pwsh
def test_windows_refresh_item_brings_the_helper_and_nothing_else(windows_pc):
    pc = windows_pc
    assert pc.item("setup")[0] == 0
    (pc.program / "helper/rgbhub_ram_helper_windows.py").write_text("# older\n")
    pc.tasks = {"RGB-Hub RAM": "Running"}
    code, said, did = pc.item("refresh")
    assert code == 0, said
    name = "helper/rgbhub_ram_helper_windows.py"
    assert (pc.program / name).read_bytes() == (pc.tree / name).read_bytes()
    assert [x.split("|")[0] for x in of("register", did)] == ["register RGB-Hub RAM"]
    assert did.index("stop RGB-Hub RAM") < did.index("start RGB-Hub RAM")
    assert not of("download", did) and not of("remove", did) and not of("sc", did)


@needs_pwsh
@pytest.mark.parametrize("name", ["setup", "refresh"])
def test_windows_setup_items_refuse_a_vm_and_anyone_but_the_admin_helper(windows_pc, name):
    pc = windows_pc
    assert pc.item(name, maker="QEMU")[::2] == (1, [])
    assert pc.item(name, KONFUSION_ELEVATED="")[::2] == (2, [])
    assert not pc.program.exists()


@needs_pwsh
def test_windows_remove_item_takes_away_what_setup_installed(windows_pc):
    pc = windows_pc
    assert pc.item("setup")[0] == 0
    pc.tasks = {"RGB-Hub RAM": "Running"}
    code, said, did = pc.item("remove")
    assert code == 0, said
    assert not pc.program.exists()
    assert of("unregister", did) == ["unregister RGB-Hub RAM"]
    for service in SERVICES:
        assert f"sc config {service} start= delayed-auto" in did
    assert not of("end process", did)  # not the hub either: it is Konfusion's
    assert pc.item("remove")[0] == 0  # nothing there: nothing to do


@needs_pwsh
def test_windows_retire_item_removes_the_two_standalone_tasks_only(windows_pc):
    pc = windows_pc
    pc.tasks = dict.fromkeys(OURS, "Running")
    code, said, did = pc.item("retire-tasks")
    assert code == 0, said
    assert sorted(of("unregister", did)) == ["unregister RGB-Hub", "unregister RGB-Hub update"]
    assert "stop RGB-Hub RAM" not in did
    pc.tasks = {"RGB-Hub RAM": "Running"}
    assert pc.item("retire-tasks")[::2] == (0, [])


@needs_pwsh
def test_windows_ram_restart_item_restarts_the_ram_task_only(windows_pc):
    pc = windows_pc
    pc.tasks = {"RGB-Hub": "Running", "RGB-Hub RAM": "Running"}
    code, said, did = pc.item("ram-restart")
    assert (code, did) == (0, ["stop RGB-Hub RAM", "start RGB-Hub RAM"]), said
    pc.tasks = {"RGB-Hub": "Running"}
    code, said, did = pc.item("ram-restart")
    assert code == 1 and "RGB-Hub RAM" in said and did == []


@needs_pwsh
@pytest.mark.parametrize("name", ["ram-restart", "refresh", "remove"])
def test_a_ram_helper_that_does_not_stop_is_said_and_never_ended_by_force(windows_pc, name):
    """It may be writing to the RAM."""
    pc = windows_pc
    assert pc.item("setup")[0] == 0
    pc.tasks = {"RGB-Hub RAM": "Running"}
    code, said, did = pc.item(name, stuck=True)
    assert code == 1 and "still running" in said and "restarted" not in said.lower()
    assert "stop RGB-Hub RAM" in did
    assert not of("start", did) and not of("end process", did) and not of("unregister", did)
    assert (pc.program / "helper/rgbhub_ram_helper_windows.py").is_file()


@needs_pwsh
def test_windows_remove_item_leaves_a_helper_alone_that_outlived_its_task(windows_pc):
    pc = windows_pc
    assert pc.item("setup")[0] == 0
    code, said, did = pc.item("remove", process=True)
    assert code == 1 and "still running" in said and "Nothing was removed" in said
    assert not of("end process", did) and not of("unregister", did) and not of("sc", did)
    assert (pc.program / "helper/rgbhub_ram_helper_windows.py").is_file()


def test_the_wait_for_the_ram_helper_is_written_once():
    stops = [
        p.name
        for p in WINDOWS.glob("*.ps1")
        if re.search(r"Milliseconds 500|Start-ScheduledTask -TaskName \$RamTask", code(p))
    ]
    assert stops == ["ram-task.ps1"]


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

    def run(maker="HP", commit=A, download="throw 'no network'"):
        script = tree / "install/windows/konfusion-install.ps1"
        command = (
            f"function Get-CimInstance {{ @{{ Manufacturer = '{maker}'; Model = 'OMEN' }} }}; "
            f"function Invoke-WebRequest {{ param($Uri, $OutFile) {download} }}; "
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
    done = run(download="Set-Content -LiteralPath $OutFile -Value 'not the pinned one'")
    assert done.returncode == 1 and "checksum differs" in done.stdout
    assert not log.exists() and not (root / "python/pythonw.exe").exists()
    assert not list(local.rglob("settings.json"))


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


@pytest.fixture
def installed(tmp_path):
    """RGB Hub as Ubuntu has it: the package in the venv's site-packages (pip copies it
    there), started through `current`; and an openrgb that only notes that it ran."""
    version = tmp_path / "rgbhub/versions" / A
    shutil.copytree(REPO / "install", version / "install")
    venv = version / ".venv"
    site = venv / "lib" / f"python3.{sys.version_info[1]}" / "site-packages"
    shutil.copytree(
        REPO / "service/rgbhub", site / "rgbhub", ignore=shutil.ignore_patterns("__pycache__")
    )
    (tmp_path / "proc").mkdir()  # for the PC's programs: RGB Hub may well be running here
    module = site / "rgbhub/platforms/linux/openrgb.py"
    module.write_text(module.read_text().replace('"/proc"', repr(str(tmp_path / "proc"))))
    (venv / "bin").mkdir()
    (venv / "bin/python").symlink_to(Path(sys.executable).resolve())
    (venv / "pyvenv.cfg").write_text(f"home = {Path(sys.executable).resolve().parent}\n")
    (tmp_path / "rgbhub/current").symlink_to(f"versions/{A}")
    program = tmp_path / "openrgb"
    names = json.dumps(
        {"Detectors": {"detectors": dict.fromkeys(["HP Omen 30L", *map(str, range(200))], True)}}
    )
    program.write_text(
        f'#!/bin/sh\necho "$*" >> \'{tmp_path}/scans\'\n[ -n "$LEARNS_NOTHING" ] && exit 0\n'
        f"printf '%s' '{names}' > \"$2/OpenRGB.json\"\n"
    )
    program.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "OPENRGB": str(program)}
    return tmp_path, env


def ask_how(home):
    """The words the log of the OpenRGB server gets, from the installed package itself."""
    ask = (
        "from pathlib import Path; from rgbhub.platforms.linux import openrgb; "
        f"print(openrgb.how_to_scan(Path({str(home / 'cfg dir')!r})))"
    )
    python = home / "rgbhub/current/.venv/bin/python"
    done = subprocess.run([python, "-I", "-c", ask], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def answer(command, env, words):
    """Run a command as in a terminal, and type `words`."""
    main, terminal = pty.openpty()
    try:
        os.write(main, words.encode() + b"\n")
        return subprocess.run(
            command, env=env, stdin=terminal, capture_output=True, text=True, timeout=60
        )
    finally:
        os.close(main)
        os.close(terminal)


def test_the_scan_is_one_command_that_is_really_there(installed):
    home, env = installed
    said = ask_how(home).strip().splitlines()
    command = shlex.split(said[-1])
    assert command[0] == "bash" and Path(command[1]).is_file()
    # Through `current`, so that it is still right after an update.
    assert command[1] == f"{home}/rgbhub/current/install/openrgb-detector-scan.sh"
    assert not {"&&", ";", "|"} & set(command)

    folder, scans = home / "cfg dir", home / "scans"
    folder.mkdir()
    assert answer(command, env, "no").returncode != 0 and not scans.exists()
    done = answer(command, env, "scan")
    assert done.returncode == 0, done.stderr
    assert len(scans.read_text().splitlines()) == 1
    # All of it is done then: every other detector off, and this OpenRGB remembered.
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None


def test_a_scan_that_learned_nothing_is_said(installed):
    home, env = installed
    command = shlex.split(ask_how(home).strip().splitlines()[-1])
    done = answer(command, env | {"LEARNS_NOTHING": "1"}, "scan")
    assert not (home / "cfg dir/openrgb-program").exists()
    assert done.returncode != 0 and "case lights stay off" in done.stderr
    assert openrgb.why_unsafe_to_start(home / "cfg dir", env["OPENRGB"])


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
    assert "only the case lights" in said.lower()
    assert "can jam the RAM lights" in said and "until you restart the PC" in said

    assert "switch RGB Hub and OpenRGB server (case lights) off" in said
    assert not (folder / "OpenRGB.json").exists()  # nothing is written for a refused start

    openrgb.write_config(folder, openrgb.DETECTORS, [seed])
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

    # Other detectors on, as after a scan that was cut off: switched off, then started.
    config = json.loads((folder / "OpenRGB.json").read_text())
    config["Detectors"]["detectors"]["Detector 1"] = True
    (folder / "OpenRGB.json").write_text(json.dumps(config))
    started.clear()
    openrgb.run()
    assert len(started) == 1
    assert json.loads((folder / "OpenRGB.json").read_text())["Detectors"]["detectors"] == detectors

    program.write_text("a newer one")
    started.clear()
    (folder / "OpenRGB.json").write_text("as it is")
    assert openrgb.run() != 0 and started == []
    assert (folder / "OpenRGB.json").read_text() == "as it is"

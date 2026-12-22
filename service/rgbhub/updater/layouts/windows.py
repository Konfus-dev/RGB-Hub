# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows: versions under `%LOCALAPPDATA%\\Programs\\RGB-Hub`, `current.txt` names the active one.

    %LOCALAPPDATA%\\Programs\\RGB-Hub\\     (the owner's: updates need no admin rights)
        python\\               Windows' embeddable Python (python.exe, pythonw.exe)
        pip.whl               pip, run from the wheel to install a version's libraries
        launcher.py           starts the hub of the version current.txt names
        current.txt           the active version's folder name
        versions\\<sha>\\       a snapshot of the repo, plus site-packages\\ (its libraries)
        updater\\              the stable updater copy the "RGB-Hub update" task runs

    C:\\Program Files\\RGB-Hub\\  (admin-writable only: the RAM helper runs with full rights)
        python\\  helper\\  install\\windows\\*.ps1

    Under Konfusion also, of the active version (Konfusion's `dir` for RGB Hub is the root):
        frontends\\web\\       the page Konfusion shows

    %LOCALAPPDATA%\\rgbhub\\runtime.json   the running hub (its pid, and since when)
    %LOCALAPPDATA%\\rgbhub\\hub-to-start   there while the updater has yet to start the hub again

The updater runs with the owner's normal rights. A version that changes the RAM
helper or the setup scripts is applied except for those. They are noted in
%LOCALAPPDATA%\\rgbhub\\pending-privileged.json and wait until the owner runs
approve-privileged.ps1 with admin rights, which copies them into Program Files;
the log says how.

Under Konfusion they wait in its own list instead, and it installs them.

Only standard-library modules here; programs are run with `subprocess`.
"""

import json
import logging
import os
import shutil
import subprocess
import time
import tomllib
import zipfile
from pathlib import Path, PureWindowsPath

from rgbhub.updater import MANAGED, RestartPutOff, UpdateError, is_sha, konfusion
from rgbhub.updater.files import replace_if_different
from rgbhub.updater.stable import refresh_updater_copy
from rgbhub.updater.store import Store, _safe_parts

log = logging.getLogger("rgbhub.updater")

TASK = "RGB-Hub"  # the scheduled task that runs launcher.py at sign-in
CREATE_NO_WINDOW = 0x08000000  # no console window flashing up from pythonw.exe
OLD_EXIT_WAIT_S = 20  # how long the old hub gets to stop after it was asked to
NEW_START_WAIT_S = 60  # how long the launcher may take to start the new hub
ASK_AGAIN_S = 3  # between two tries of something Windows did not do
HUB_START_S = 600  # a hub writes `started` at most this long after its process began
ERROR_INVALID_PARAMETER = 87  # OpenProcess: no process has this pid
STILL_ACTIVE = 259  # GetExitCodeProcess
SECONDS_1601_TO_1970 = 11_644_473_600
# What finish-setup.ps1 installs into Program Files: (folder in a version, files).
PRIVILEGED = (("helper", "*.py"), ("install/windows", "*.ps1"), ("install/windows", "*.py"))
# ...except the installer, which runs with the owner's rights (as verify_update.py's list).
NOT_PRIVILEGED = frozenset({"install.ps1"})
# ...and Konfusion's, which it runs from the files it checked itself.
KONFUSIONS = "konfusion-"
LAUNCHER = "service/rgbhub/platforms/windows/launcher.py"
PAGE = "frontends/web"
# Run by the embeddable python.exe: pip from pip.whl (first argument), with the rest.
PIP_CODE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "from pip._internal.cli.main import main; sys.exit(main())"
)


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    kw.setdefault("timeout", 900)
    if os.name == "nt":
        kw.setdefault("creationflags", CREATE_NO_WINDOW)
    return subprocess.run(cmd, check=False, **kw)


def _pid_alive(pid: int) -> bool:
    """Is process `pid` running? (On Windows os.kill would end it, so ask tasklist.)"""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    return _listed_by_tasklist(pid)


def _listed_by_tasklist(pid: int, run=_run) -> bool:
    """False only when tasklist says so: no answer does not mean the process is gone."""
    try:
        done = run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("tasklist does not answer: %s", e)
        return True
    if done.returncode != 0 or not ((done.stdout or "") + (done.stderr or "")).strip():
        return True
    return f'","{pid}",' in (done.stdout or "")


def _process_info(pid: int) -> tuple[str, float]:
    """(program, when it started) of a running process, from the kernel, for when
    WMI does not answer. ProcessLookupError: there is no such process; another
    OSError: Windows does not say. The handle it opens can only read this."""
    if os.name != "nt":
        raise OSError("not on Windows")
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        wintypes.LPDWORD,
    ]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[wintypes.LPFILETIME] * 4]

    # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == ERROR_INVALID_PARAMETER:
            raise ProcessLookupError(pid)
        raise OSError(f"OpenProcess: error {error}")
    try:
        code = wintypes.DWORD()
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        created, *others = (wintypes.FILETIME() for _ in range(4))
        times = [ctypes.byref(t) for t in (created, *others)]
        if not (
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            and kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
            and kernel32.GetProcessTimes(handle, *times)
        ):
            raise OSError(f"asking about process {pid}: error {ctypes.get_last_error()}")
    finally:
        kernel32.CloseHandle(handle)
    if code.value != STILL_ACTIVE:
        raise ProcessLookupError(pid)
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime  # 100 ns, since 1601
    return path.value, ticks / 1e7 - SECONDS_1601_TO_1970


def _local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def default_root() -> Path:
    return _local_appdata() / "Programs" / "RGB-Hub"


def default_program_files() -> Path:
    return Path(os.environ.get("ProgramFiles") or "C:\\Program Files") / "RGB-Hub"


def build(root: Path) -> "WindowsLayout":
    return WindowsLayout(root)


def windows_requirements(version: Path) -> list[str]:
    """The `windows` extra of the version's pyproject.toml: what goes into site-packages."""
    path = Path(version) / "service" / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        wanted = data["project"]["optional-dependencies"]["windows"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise UpdateError(f"cannot read the Windows libraries from {path}: {e}") from e
    if not isinstance(wanted, list) or not all(
        isinstance(w, str) and w.strip() and not w.lstrip().startswith("-") for w in wanted
    ):
        raise UpdateError(f"odd list of Windows libraries in {path}")
    return wanted


def unpack_wheels(wheels: Path, target: Path) -> None:
    """Unpack every wheel in `wheels` into `target` (what pip install --target does,
    for wheels: no scripts, no compiling)."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(Path(wheels).glob("*.whl")):
        try:
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    parts = _safe_parts(info.filename)
                    if info.is_dir() or not parts[-1]:
                        continue
                    if parts[0].endswith(".data"):
                        if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                            continue  # scripts, headers, data: not needed
                        parts = parts[2:]
                    dest = target.joinpath(*parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as source, open(dest, "wb") as out:
                        shutil.copyfileobj(source, out)
        except (OSError, zipfile.BadZipFile) as e:
            raise UpdateError(f"could not unpack {path.name}: {e}") from e


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


class WindowsLayout:
    def __init__(
        self,
        root: Path,
        *,
        run=_run,
        sleep=time.sleep,
        program_files: Path | None = None,
        data: Path | None = None,
        wheels: Path | None = None,
        pid_alive=_pid_alive,
        is_hub=None,
        process_info=_process_info,
    ):
        """`wheels`: a folder of wheels to unpack instead of running pip (the
        first install, made from Ubuntu, where Windows' Python cannot run)."""
        self.root = Path(root)
        self.current_txt = self.root / "current.txt"
        self.program_files = Path(program_files) if program_files else default_program_files()
        self.data = Path(data) if data else _local_appdata() / "rgbhub"
        self.wheels = Path(wheels) if wheels else None
        self.managed = (self.root / MANAGED).exists()
        self._run = run
        self._sleep = sleep
        self._pid_alive = pid_alive
        self._is_hub = is_hub or self._process_is_hub
        self._process_info = process_info
        self._hub_to_start = self.data / "hub-to-start"  # we ended the hub; it must come back
        self._took_over = False  # this run restarted the hub: it is not quit by the owner
        self._started_before: float | None = None
        self._left_quit = False
        self._activated: Path | None = None

    # ---- helpers --------------------------------------------------------------

    @property
    def python(self) -> Path:
        return self.root / "python" / "python.exe"

    def _check(self, cmd: list[str], what: str) -> None:
        done = self._run(cmd)
        if done.returncode != 0:
            detail = (getattr(done, "stderr", "") or "").strip().splitlines()[-1:]
            raise UpdateError(f"{what} failed ({done.returncode}) {' '.join(detail)}".strip())

    def _hub(self) -> dict | None:
        """The running hub's runtime.json ({"pid", "started"} count), or None.
        A hub that died without cleaning up leaves its file behind."""
        try:
            info = json.loads((self.data / "runtime.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not (
            isinstance(info, dict)
            and type(info.get("pid")) is int
            and type(info.get("started")) in (int, float)
        ):
            return None
        return info

    def _process_is_hub(self, pid: int, started: float) -> bool | None:
        """Is process `pid` the hub that said it `started` then, and not a program
        that got its pid later? None: Windows does not say."""
        for last in (False, True):
            answer = self._ask_powershell(pid)
            if answer is not None:
                return answer
            if not last:
                self._sleep(ASK_AGAIN_S)
        try:
            exe, began = self._process_info(pid)
        except ProcessLookupError:
            return False
        except OSError as e:
            log.warning("Windows does not say what process %s is: %s", pid, e)
            return None
        if not self._our_python(exe):
            return False
        # The hub was process `pid` when it wrote `started`. One that ran then and still
        # does is the hub; a later one may be the launcher, or a clock that was changed.
        return True if 0 <= started - began <= HUB_START_S else None

    def _our_python(self, exe: str) -> bool:
        return PureWindowsPath(exe).parent == PureWindowsPath(str(self.root)) / "python"

    def _ask_powershell(self, pid: int) -> bool | None:
        ask = (
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            "$ErrorActionPreference = 'Stop'; "
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
            "if ($p) { $p | Select-Object Name, ExecutablePath, CommandLine | ConvertTo-Json } "
            "else { 'none' }"
        )
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ask]
        try:
            done = self._run(cmd, timeout=30, encoding="utf-8-sig", stdin=subprocess.DEVNULL)
            if done.returncode != 0:
                return None
            if done.stdout.strip() == "none":
                return False
            info = json.loads(done.stdout)
            name, exe, command = info["Name"], info["ExecutablePath"], info["CommandLine"]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return None
        if isinstance(exe, str) and not self._our_python(exe):
            return False
        if isinstance(exe, str) and isinstance(command, str):
            # In the launcher's CHILD_CODE; not in the launcher's or the updater's own command.
            return "rgbhub.__main__" in command
        # Windows keeps another account's path and command to itself, but not the name.
        if isinstance(name, str) and name.lower() not in ("python.exe", "pythonw.exe"):
            return False
        return None

    def _write_json(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)

    def paused(self) -> bool:
        return False

    def pid_alive(self, pid: int) -> bool:
        return self._pid_alive(pid)

    def look_for_hub(self) -> None:
        """A hub that came back by itself needs no start any more: should the owner
        quit it later, it stays quit."""
        if self._hub_to_start.exists():
            self.hub_is_back()

    def hub_is_back(self) -> bool:
        """Does a hub run that started after the updater last ended one (else: after the
        last switch), so that it is the active version's? (At sign-in, or by Konfusion.)
        Then nobody has to start it."""
        info = self._hub()
        since = self._hub_to_start if self._hub_to_start.exists() else self.current_txt
        try:
            if info is None or info["started"] <= since.stat().st_mtime:
                return False
        except OSError:
            return False
        if self._is_hub(info["pid"], info["started"]) is not True:
            return False
        self._forget_hub_to_start()
        return True

    def _forget_hub_to_start(self) -> None:
        try:
            self._hub_to_start.unlink(missing_ok=True)
        except OSError as e:
            log.warning("could not remove %s: %s", self._hub_to_start, e)

    # ---- Layout -----------------------------------------------------------------

    def prepare(self, version: Path) -> None:
        """Give the version its site-packages: a copy of the active version's when
        the Windows libraries did not change, else pip (from pip.whl)."""
        version = Path(version)
        target = version / "site-packages"
        partial = version / ".site-packages.partial"
        _remove(partial)
        if self.wheels is not None:
            unpack_wheels(self.wheels, partial)
        else:
            wanted = windows_requirements(version)
            active = self.current_commit()
            if active and version == Store(self.root).beside(active):
                active = None  # made again because it is damaged: its libraries may be too
            have = self.root / "versions" / active / "site-packages" if active else None
            if have is not None and have.is_dir() and self._same_libraries(have.parent, wanted):
                shutil.copytree(have, partial)
            else:
                cmd = [str(self.python), "-I", "-c", PIP_CODE, str(self.root / "pip.whl")]
                cmd += ["install", "--quiet", "--disable-pip-version-check", "--no-input"]
                cmd += ["--only-binary=:all:", "--target", str(partial), *wanted]
                self._check(cmd, "installing the Python packages")
                partial.mkdir(exist_ok=True)
        _remove(target)
        os.rename(partial, target)

    @staticmethod
    def _same_libraries(version: Path, wanted: list[str]) -> bool:
        try:
            return windows_requirements(version) == wanted
        except UpdateError:
            return False

    def self_check(self, version: Path) -> bool:
        launcher = self.root / "launcher.py"
        if self.managed:  # the one in the root may be too old to be asked
            launcher = Path(version) / LAUNCHER
        cmd = [str(self.python), "-I", str(launcher), "--root", str(self.root)]
        done = self._run([*cmd, "--self-check", Path(version).name])
        if done.returncode != 0:
            log.warning("self-check: %s", (done.stderr or done.stdout or "").strip()[-300:])
        return done.returncode == 0

    def privileged_changes(self, old: Path | None, new: Path) -> list[str]:
        """Compared with what is installed in Program Files, not with the old
        version: a missing or different installed copy both count."""
        changed = []
        for folder, pattern in PRIVILEGED:
            for source in sorted((Path(new) / folder).glob(pattern)):
                if source.name in NOT_PRIVILEGED or source.name.startswith(KONFUSIONS):
                    continue
                try:
                    have = (self.program_files / folder / source.name).read_bytes()
                except OSError:
                    have = None
                if have != source.read_bytes():
                    changed.append(f"{folder}/{source.name}")
        return changed

    def request_privileged(self, new: Path, changes: list[str]) -> None:
        """Only noted: the owner installs them (see pending_notice)."""
        pending = {"version": Path(new).name, "changes": list(changes)}
        self._write_json(self.data / "pending-privileged.json", pending)
        log.warning("%s", self._how_to_approve(Path(new).name))

    def _how_to_approve(self, version: str) -> str:
        script = self.program_files / "install" / "windows" / "approve-privileged.ps1"
        return (
            f"The parts of update {version[:7]} that need admin rights are not installed yet. "
            'To install them, run this in a PowerShell window opened with "Run as '
            f'administrator": powershell -ExecutionPolicy Bypass -File "{script}" '
            f'-From "{self.root / "versions" / version}"'
        )

    def pending_notice(self) -> str | None:
        """What the owner still has to do for the active version, if anything. (After
        a roll-back, the parts of the version that failed are not wanted.) The note goes
        once they are installed, by whomever."""
        note = self.data / "pending-privileged.json"
        try:
            text = note.read_text(encoding="utf-8")
            version = json.loads(text)["version"]
        except (OSError, ValueError, TypeError, KeyError):
            return None
        active = self.current_commit()
        folder = self.root / "versions" / (active or "none")
        if folder.is_dir() and not self.privileged_changes(None, folder):
            try:
                note.unlink()
            except OSError as e:
                log.warning("could not remove %s: %s", note, e)
            return None
        if not is_sha(version) or version != active:
            return None
        if self.managed:
            return "Parts of RGB Hub that need admin rights wait for your OK in Konfusion"
        return self._how_to_approve(version)

    def setup_missing(self) -> bool:
        needed = ("helper/rgbhub_ram_helper_windows.py", "python/pythonw.exe")
        return not all((self.program_files / name).is_file() for name in needed)

    def deactivate(self) -> None:
        self.current_txt.unlink(missing_ok=True)

    def activate(self, version: Path) -> None:
        version = Path(version)
        self.root.mkdir(parents=True, exist_ok=True)
        if self.managed:
            self._bring_to_root(version)
            self._forget_hub_to_start()  # Konfusion starts it
        tmp = self.root / ".current.txt.tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write(version.name + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.current_txt)
        self._activated = version

    def _bring_to_root(self, version: Path) -> None:
        """What Konfusion looks for in the root: the launcher and the page. A version
        from before Konfusion has neither: then what is there stays."""
        launcher = version / LAUNCHER
        if launcher.is_file() and b'"--once"' in launcher.read_bytes():
            replace_if_different(launcher.read_bytes(), self.root / "launcher.py")
        source, page = version / PAGE, self.root / PAGE
        if not source.is_dir():
            return
        files = {p.relative_to(source) for p in source.rglob("*") if p.is_file()}
        for name in sorted(files):
            replace_if_different((source / name).read_bytes(), page / name)
        for old in [p for p in page.rglob("*") if p.is_file()]:
            if old.relative_to(page) not in files:
                old.unlink()

    def restart_hub(self) -> None:
        """End the running hub and run its task again: the launcher then starts the
        version current.txt names."""
        info = self._hub()
        self._started_before = info["started"] if info else None
        self._left_quit = info is None and not self._took_over and not self._hub_to_start.exists()
        if self._left_quit:
            # No runtime.json: the owner quit the hub. Not ours to start again.
            log.info("the hub is not running (the owner quit it); not starting it")
            return
        if self._took_over:
            self._note_hub_to_start()  # going back: also when the next line raises
        running = info is not None and self._known_hub(info)
        # From here on the hub may be gone because of us: asked to stop, it removes its
        # runtime.json. Noted in a file too, for a run after one that could not start it.
        self._took_over = True
        self._note_hub_to_start()
        if running:
            # Asked, it leaves the Default look and ends with 0, so its launcher ends too.
            self._run([self._taskkill(), "/PID", str(info["pid"])])
            running = not self._ended(info["pid"]) and self._known_hub(info)
        # A launcher still there would start the hub itself, or keep /Run from working.
        self._run(["schtasks", "/End", "/TN", TASK])
        if running and self._known_hub(info):
            log.info("the old hub (pid %s) did not end; stopping it", info["pid"])
            self._run([self._taskkill(), "/PID", str(info["pid"]), "/T", "/F"])
        self._start_hub()
        self._forget_hub_to_start()

    def _known_hub(self, info: dict) -> bool:
        """Is the hub of this runtime.json running? RestartPutOff when Windows does not
        say: it must not be ended then, and a second one could not start beside it."""
        answer = self._is_hub(info["pid"], info["started"])
        if answer is None:
            raise RestartPutOff(f"Windows does not say whether process {info['pid']} is the hub")
        return answer

    def _note_hub_to_start(self) -> None:
        try:
            self._hub_to_start.touch()
        except OSError as e:
            log.warning("could not write %s: %s", self._hub_to_start, e)

    def _start_hub(self) -> None:
        cmd = ["schtasks", "/Run", "/TN", TASK]
        try:
            self._check(cmd, "starting the hub")
        except (UpdateError, OSError, subprocess.SubprocessError) as e:
            log.warning("%s; trying once more", e)
            self._sleep(ASK_AGAIN_S)
            self._check(cmd, "starting the hub")

    @staticmethod
    def _taskkill() -> str:
        system = Path(os.environ.get("SystemRoot") or "C:\\Windows")
        return str(system / "System32" / "taskkill.exe")

    def _ended(self, pid: int) -> bool:
        """Wait for the old hub to go: two would fight over the lights."""
        for _ in range(OLD_EXIT_WAIT_S):
            if not self._pid_alive(pid):
                return True
            self._sleep(1)
        return False

    def hub_healthy(self, wait_s: int) -> bool:
        """A new hub started (runtime.json's `started` changed) and is the same,
        running one `wait_s` later. (A hub the owner had quit stays quit: nothing to check.)"""
        if self._left_quit:
            return True
        for _ in range(NEW_START_WAIT_S):
            info = self._hub()
            if (
                info is not None
                and info["started"] != self._started_before
                and self._pid_alive(info["pid"])
            ):
                break
            self._sleep(1)
        else:
            return False
        self._sleep(wait_s)
        again = self._hub()
        healthy = (
            again is not None
            and (again["pid"], again["started"]) == (info["pid"], info["started"])
            and self._pid_alive(again["pid"])
        )
        if healthy and self._activated is not None:
            # Only a version seen working gets to replace the updater.
            try:
                refresh_updater_copy(self._activated, self.root, "windows")
            except Exception as e:
                log.warning("kept the old updater: %s", e)
        return healthy

    def busy(self) -> bool:
        return False

    def notify(self, text: str) -> None:
        """The log, and Konfusion where it is installed."""
        log.info("%s", text)
        konfusion.tell(self.data.parent, "notify", "RGB Hub", text)

    def current_commit(self) -> str | None:
        try:
            name = self.current_txt.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return name if is_sha(name) else None

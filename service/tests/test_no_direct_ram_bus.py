# SPDX-License-Identifier: GPL-3.0-or-later
"""Nothing in this project may talk to the RAM's control bus (SMBus / I2C).

On the OMEN 45L any direct read or write to the RAM light controllers
(0x61 / 0x63) jams the bus until the next reboot; it happened three times.
The worst case is worse: a write landing on a stick's SPD EEPROM (0x50-0x57)
can corrupt it for good. RAM lighting goes through the BIOS only (see
helper/rgbhub_ram_helper.py).

This scans every code file in the repo (Python, shell, Batocera hooks,
systemd units, the GNOME extension) for ways of reaching the bus. Reading
the kernel's list of devices under /sys/bus/i2c/devices to see whether a
stick is fitted does not touch the bus and is allowed, in the files named
in ALLOWED below.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
THIS_FILE = Path(__file__).resolve()

SKIP_DIRS = {".git", ".venv", "__pycache__", "build", "dist", ".superpowers", "node_modules"}
SKIP_SUFFIXES = {".md", ".ko", ".compiled", ".png", ".jpg", ".jpeg", ".gif", ".pyc", ".svg"}

# (pattern, why it is forbidden)
FORBIDDEN = [
    (r"\bimport\s+smbus2?\b|\bfrom\s+smbus2?\b", "SMBus library"),
    (r"\bsmbus2?\.", "SMBus library"),
    (r"\b(?:import|from)\s+(?:periphery|pyftdi\.i2c|i2c|pyi2c|fcntl)\b", "raw bus access"),
    (r"\bioctl\b", "raw ioctl (I2C_SLAVE / I2C_RDWR)"),
    (r"\bI2C_(?:SLAVE|RDWR|SMBUS)\b", "I2C ioctl"),
    (r"/dev/i2c", "the I2C device nodes"),
    (r"\bi2c(?:get|set|detect|transfer|dump)\b", "i2c-tools"),
    (r"\bdecode-dimms\b", "i2c-tools (reads the SPD EEPROM)"),
    (r"\bi2c-tools\b", "i2c-tools"),
    # Windows: the port-access drivers that SMBus tools (OpenRGB among them) use.
    (r"(?i)\bwinring0|\binpout", "raw port access on Windows"),
    # PowerShell that compiles C# or imports DLL functions can call any driver,
    # so none is allowed anywhere (the RAM helper's WMI call needs neither).
    (r"(?i)\bAdd-Type\b", "PowerShell compiling C# (Add-Type)"),
    (r"(?i)\bDllImport\b", "PowerShell / C# importing DLL functions (DllImport)"),
]

# ctypes reaches any C function, so it is allowed only where Windows' own desktop
# functions are called (the focused window, icons, wallpaper, session), and
# only into the DLLs in WINDOWS_DLLS below (none of which reaches a bus). The updater
# asks kernel32 what a process is; test_the_updater_only_asks_about_a_process pins that.
WINDOWS_UPDATER = "service/rgbhub/updater/layouts/windows.py"
CTYPES_FILES = {
    f"service/rgbhub/platforms/windows/{name}.py"
    for name in ("focus", "icons", "wallpaper", "session", "__init__")
} | {WINDOWS_UPDATER}
WINDOWS_DLLS = {
    "user32", "kernel32", "shell32", "gdi32", "ole32", "combase", "dwmapi", "advapi32",
}  # fmt: skip
# ctypes (or its C half, _ctypes) named in an import line, or imported by name.
IMPORTS_CTYPES = re.compile(
    r"^\s*(?:import|from)\b.*\b_?ctypes\b"
    r"|\b(?:__import__|import_module)\(\s*[\"']_?ctypes\b",
    re.MULTILINE,
)
# Any way of loading a DLL: ctypes.WinDLL("x"), windll.x, cdll.LoadLibrary("x"), and the
# ways that hide the name (windll["x"], getattr(windll, x)), which are never allowed.
LOADS_DLL = re.compile(
    r"\b(?:WinDLL|CDLL|OleDLL|PyDLL|LoadLibrary\w*)\s*\(\s*(?P<call>[^,)]*)"
    r"|\b(?:windll|oledll|cdll|pydll)\.(?P<attr>\w+)"
    r"|(?P<hidden>\b(?:windll|oledll|cdll|pydll)\s*\[|\bgetattr\(\s*(?:ctypes\.)?"
    r"(?:windll|oledll|cdll|pydll)\b)",
    re.IGNORECASE,
)
# Kernel32 can open a driver's device (\\.\RwDrv, \\?\GLOBALROOT\Device\...) and send it
# raw requests: that is how port / SMBus drivers are reached. Only named pipes
# (\\.\pipe\...) and HID devices (hidapi's \\?\hid#... paths) may be named.
DEVICE_ACCESS = [
    (re.compile(r"DeviceIoControl"), "raw driver requests (DeviceIoControl)"),
    (
        re.compile(r"(?:\\{2,4}|/{2})[.?][\\/](?![\\/]*(?:pipe[\\/]|hid#))", re.IGNORECASE),
        "a device path other than a named pipe or a HID device",
    ),
]
# Kernel drivers that give programs raw port / SMBus access on Windows.
PORT_DRIVERS = re.compile(r"(?i)winring0|inpout|pawnio")

# Mentions of the I2C bus that are allowed, and why. Only these files may
# mention I2C at all; anything else that does is flagged by the test below.
ALLOWED = {
    # Reads /sys/bus/i2c/devices/*/name to see which slots have a stick.
    # Plain sysfs files the kernel fills in; no bus traffic.
    "helper/rgbhub_ram_helper.py": "sysfs presence check",
    "service/rgbhub/platforms/linux/ram.py": "sysfs presence check",
    # Loads the i2c-dev module at boot because OpenRGB expects it. Loading
    # the module sends nothing; OpenRGB's RAM detectors are switched off.
    "install/setup.sh": "loads the i2c-dev module for OpenRGB",
    # The udev rule that locks the RAM's SMBus to root (matches the i2c-dev
    # subsystem by name; sends nothing).
    "install/71-rgbhub-ram-bus-lock.rules": "locks the SMBus device node to root",
}
I2C_MENTION = re.compile(r"i2c", re.IGNORECASE)

# fcntl is how a program would send the bus requests (ioctl, forbidden above), so
# only this file may import it, for the lock on settings.json (flock).
FCNTL_FILE = "service/rgbhub/core/filelock.py"


def code_files():
    for path in sorted(REPO.rglob("*")):
        if not path.is_file() or path.resolve() == THIS_FILE:
            continue
        rel = path.relative_to(REPO)
        dirs = rel.parts[:-1]
        if set(dirs) & SKIP_DIRS or any(d.startswith(".") or d.endswith(".egg-info") for d in dirs):
            continue
        if path.suffix in SKIP_SUFFIXES:
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue  # binary
        yield rel.as_posix(), text


FILES = list(code_files())


def test_the_scan_sees_the_code():
    names = {name for name, _ in FILES}
    # If these go missing the scan has stopped looking where the code is.
    for expected in (
        "helper/rgbhub_ram_helper.py",
        "service/rgbhub/platforms/linux/ram.py",
        "service/rgbhub/devices/omen_pc/ram.py",
        "helper/rgbhub_ram_helper_windows.py",
        "service/rgbhub/platforms/windows/ram.py",
        "install/install-user.sh",
        "install/setup.sh",
        "frontends/batocera/services/rgb_hub",
        "systemd/openrgb-server.service",
        "frontends/gnome-shell/rgbhub@konfus-dev.github.io/extension.js",
    ):
        assert expected in names
    assert len(FILES) > 50


@pytest.mark.parametrize("pattern,why", FORBIDDEN, ids=[why for _, why in FORBIDDEN])
def test_nothing_reaches_the_ram_bus_directly(pattern, why):
    regex = re.compile(pattern)
    hits = [
        f"{name}:{number}: {line.strip()}"
        for name, text in FILES
        for number, line in enumerate(text.splitlines(), 1)
        if regex.search(line) and not (name == FCNTL_FILE and line.strip() == "import fcntl")
    ]
    assert hits == [], f"{why} found; this jams the RAM bus on the OMEN 45L:\n" + "\n".join(hits)


# The code that deals with the RAM. None of it may name the light controllers'
# own bus addresses: it only ever names them as the BIOS wants them (0xC0-0xC6).
RAM_CODE = [
    name
    for name, _ in FILES
    if name.startswith(("helper/", "service/rgbhub/platforms/windows/"))
    or name
    in {
        "service/rgbhub/platforms/linux/ram.py",
        "service/rgbhub/devices/omen_pc/ram.py",
    }
]
CONTROLLER_ADDRESS = re.compile(r"\b0x6[13]\b|\b0x[cC][2-7]\s*>>|\b9[79]\b", re.IGNORECASE)


def test_the_ram_code_never_names_the_controllers_bus_addresses():
    assert "helper/rgbhub_ram_helper_windows.py" in RAM_CODE
    assert "service/rgbhub/platforms/windows/ram.py" in RAM_CODE
    hits = [
        f"{name}:{number}: {line.strip()}"
        for name, text in FILES
        if name in RAM_CODE
        for number, line in enumerate(text.splitlines(), 1)
        if CONTROLLER_ADDRESS.search(line)
    ]
    assert hits == [], "\n".join(hits)


def test_the_ctypes_check_sees_every_import():
    for line in (
        "import ctypes",
        "import os, ctypes",
        "from ctypes import wintypes",
        "    import ctypes.wintypes as w",
        "import _ctypes",
        'ct = importlib.import_module("ctypes")',
        "ct = __import__('ctypes')",
    ):
        assert IMPORTS_CTYPES.search(line), line
    assert not IMPORTS_CTYPES.search("# ctypes is used in focus.py")


def test_ctypes_only_in_the_windows_desktop_files():
    using = {name for name, text in FILES if IMPORTS_CTYPES.search(text)}
    assert using <= CTYPES_FILES, sorted(using - CTYPES_FILES)
    assert "service/rgbhub/platforms/windows/focus.py" in using  # the scan sees them


def test_the_updater_only_asks_about_a_process():
    """Its ctypes: five kernel32 functions that read what a process is, no more."""
    text = dict(FILES)[WINDOWS_UPDATER]
    assert re.findall(r"^.*\bimport\b.*ctypes.*$|^.*ctypes.*\bimport\b.*$", text, re.MULTILINE) == [
        "    import ctypes",
        "    from ctypes import wintypes",
    ]
    assert set(re.findall(r"\bctypes\.(\w+)", text)) == {
        "WinDLL", "get_last_error", "byref", "create_unicode_buffer",
    }  # fmt: skip
    assert text.count("ctypes.WinDLL(") == 1
    assert 'kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)' in text
    assert set(re.findall(r"\bkernel32\b(?!\")(?!\s*=)(\S\w*)", text)) == {
        ".OpenProcess", ".GetExitCodeProcess", ".QueryFullProcessImageNameW",
        ".GetProcessTimes", ".CloseHandle",
    }  # fmt: skip
    # PROCESS_QUERY_LIMITED_INFORMATION: such a handle can change nothing.
    assert re.findall(r"kernel32\.OpenProcess\((.*)\)", text) == ["0x1000, False, pid"]


def _dll_name(match: re.Match) -> str:
    """The DLL a LOADS_DLL match loads: its file name without folder or ".dll"
    (anything that is not a plain name, like a variable, stays as written)."""
    if match["hidden"] is not None:
        return "<hidden name>"
    if match["attr"] is not None:
        return match["attr"].lower()
    # A folder in the name is never allowed: Windows' own DLLs are found by name alone.
    name = match["call"].strip().lstrip("rRbB").strip("\"'")
    return name.lower().removesuffix(".dll")


def test_only_windows_own_dlls_are_loaded():
    hits = [
        f"{name}:{number}: {line.strip()}"
        for name, text in FILES
        if name.startswith(("service/", "helper/"))
        for number, line in enumerate(text.splitlines(), 1)
        for match in LOADS_DLL.finditer(line)
        if _dll_name(match) not in WINDOWS_DLLS
    ]
    assert hits == [], "Only Windows' own DLLs may be loaded:\n" + "\n".join(hits)


def test_the_dll_check_catches_other_dlls():
    def names(line):
        return [_dll_name(m) for m in LOADS_DLL.finditer(line)]

    assert names('ctypes.WinDLL("user32", use_last_error=True)') == ["user32"]
    assert names("ctypes.windll.kernel32.Beep(1, 1)") == ["kernel32"]
    assert names('ctypes.WinDLL("user32.dll")') == ["user32"]
    assert names('ctypes.WinDLL(r"C:\\Tools\\WinRing0x64.dll")') == [r"c:\tools\winring0x64"]
    assert names('ctypes.WinDLL(r"C:\\x\\user32.dll")') == [r"c:\x\user32"]  # not allowed
    assert names('ctypes.windll["user32"]') == ["<hidden name>"]
    assert names("getattr(ctypes.windll, name)") == ["<hidden name>"]
    assert names("getattr(windll, 'user32')") == ["<hidden name>"]
    assert names('ctypes.cdll.LoadLibrary("inpoutx64.dll")') == ["loadlibrary"]
    assert names("ctypes.CDLL(path)") == ["path"]


def _device_access(line: str) -> list[str]:
    return [why for regex, why in DEVICE_ACCESS if regex.search(line)]


def test_no_raw_device_access():
    hits = [
        f"{name}:{number}: {line.strip()} ({', '.join(_device_access(line))})"
        for name, text in FILES
        if name.startswith(("service/", "helper/"))
        for number, line in enumerate(text.splitlines(), 1)
        if _device_access(line)
    ]
    assert hits == [], "\n".join(hits)


def test_the_device_check_catches_driver_paths():
    for line in (
        r'k.CreateFileW(r"\\.\RwDrv", 0, 0, None, 3, 0, None)',
        'k.CreateFileW("\\\\\\\\.\\\\WinRing0_1_2_0", 0)',
        r'open(r"\\?\GLOBALROOT\Device\PawnIO")',
        'open("//./PhysicalDrive0")',
        r'k.CreateFileW(r"\\.\pipeline_driver")',  # not a pipe: no "\" after "pipe"
        "k.DeviceIoControl(handle, code, data, len(data), None, 0, None, None)",
        "ntdll.NtDeviceIoControlFile(handle)",
    ):
        assert _device_access(line), line
    for line in (
        r'PIPE = r"\\.\pipe\rgbhub-ram"',
        'PIPE = "\\\\\\\\.\\\\pipe\\\\rgbhub-ram"',
        r'icon = r"C:\\Games\\Doom.exe"',
        r'path = b"\\?\hid#vid_103c&pid_84fd"',
        'url = "http://127.0.0.1:8000/"',
    ):
        assert not _device_access(line), line


def test_no_port_access_drivers_are_named():
    hits = [
        f"{name}:{number}: {line.strip()}"
        for name, text in FILES
        if name.startswith(("service/", "helper/"))
        for number, line in enumerate(text.splitlines(), 1)
        if PORT_DRIVERS.search(line)
    ]
    assert hits == [], "\n".join(hits)


def test_only_the_listed_files_mention_i2c():
    mentioning = {name for name, text in FILES if I2C_MENTION.search(text)}
    unexpected = mentioning - set(ALLOWED)
    assert not unexpected, (
        "These files mention I2C. Direct RAM bus access is forbidden; if this is only a "
        f"sysfs presence check, add it to ALLOWED with the reason: {sorted(unexpected)}"
    )


def test_i2c_mentions_in_code_are_sysfs_reads_only():
    for name in ("helper/rgbhub_ram_helper.py", "service/rgbhub/platforms/linux/ram.py"):
        text = dict(FILES)[name]
        for line in text.splitlines():
            if I2C_MENTION.search(line) and "/" in line and '"' in line:
                assert '"/sys/bus/i2c/devices"' in line, line


def test_setup_only_loads_the_module():
    lines = [
        line.strip()
        for line in dict(FILES)["install/setup.sh"].splitlines()
        if I2C_MENTION.search(line) and not line.strip().startswith(("#", "echo"))
    ]
    assert lines == [
        "printf 'i2c-dev\\n' > /etc/modules-load.d/i2c-dev.conf",
        'modprobe i2c-dev || warn "could not load i2c-dev"',
        # the lock: the rule file installed, udev told, earlier access taken back
        "udevadm trigger --subsystem-match=i2c-dev --action=change",
        "for bus in /sys/class/i2c-dev/*; do",
    ]


def other_uses_of_fcntl(text):
    """Every mention of fcntl but the plain import and the four names a lock needs."""
    allowed = {f"fcntl.{name}" for name in ("flock", "LOCK_EX", "LOCK_NB", "LOCK_UN")}
    text = re.sub(r"^ *import fcntl$", "", text, flags=re.MULTILINE)
    return [use for use in re.findall(r"\bfcntl\b(?:\s*\.\s*\w+)*", text) if use not in allowed]


def test_fcntl_is_only_used_to_lock_a_file():
    text = dict(FILES)[FCNTL_FILE]
    assert "import fcntl\n" in text and other_uses_of_fcntl(text) == []
    assert "/dev" not in text


@pytest.mark.parametrize(
    "trick",
    [
        'getattr(fcntl, "io" + "ctl")(bus, 0x703, 0x61)',
        "f = fcntl",
        "import fcntl as f",
        "import fcntl; f = fcntl",
        "from fcntl import *",
        "fcntl.flock.__self__",
        "vars(fcntl)",
    ],
)
def test_reaching_the_rest_of_fcntl_is_noticed(trick):
    assert other_uses_of_fcntl(dict(FILES)[FCNTL_FILE] + trick + "\n") != []


# --- programs the service may start --------------------------------------------

# Every place in the Python code that starts another program, and why it is safe.
ALLOWED_PROGRAMS = {
    "service/rgbhub/platforms/gnome/gnome_migrate.py": "dconf dump: reads old settings",
    "service/rgbhub/platforms/linux/openrgb.py": (
        "becomes the OpenRGB server, after the checks of --check-program (Konfusion)"
    ),
    "service/rgbhub/platforms/linux/ram.py": "dmidecode -t 17: the BIOS's memory table, no bus",
    "install/enable-gnome-extension.py": "gsettings get/set org.gnome.shell (installer)",
    "helper/rgbhub_ram_helper_windows.py": "Windows PowerShell: HP's BIOS WMI method, no bus",
    "service/rgbhub/platforms/windows/__init__.py": (
        "PowerShell Get-CimInstance Win32_ComputerSystem (VM check)"
    ),
    "service/rgbhub/platforms/windows/launcher.py": "the hub itself, in a child Python",
    "service/rgbhub/updater/layouts/gnome.py": (
        "updater (Ubuntu): venv + pip for a version, its self-check, systemctl --user (restart, "
        "show, daemon-reload), notify-send, systemd-run of the approval prompt (pkexec setup.sh)"
    ),
    "service/rgbhub/updater/layouts/batocera.py": "updater (Batocera): a version's self-check",
    "service/rgbhub/updater/layouts/windows.py": (
        "updater (Windows): pip from pip.whl for a version, its self-check (launcher.py), "
        "schtasks /End and /Run of the hub's task, tasklist (is the hub running), PowerShell "
        "Get-CimInstance Win32_Process (is it the hub), taskkill (ends the hub)"
    ),
    "service/rgbhub/updater/stable.py": "updater: its own new copy, once, with --check",
}
STARTS_PROGRAM = re.compile(r"\bsubprocess\b|\bos\.(?:system|popen|exec\w*|spawn\w*)\b")


def test_python_starts_only_the_listed_programs():
    starting = {
        name
        for name, text in FILES
        if name.endswith(".py") and not name.startswith("service/tests/")
        if STARTS_PROGRAM.search(text)
    }
    assert starting == set(ALLOWED_PROGRAMS)
    commands = re.findall(
        r'\["dconf", "dump"|\("dmidecode", "-t", "17"\)'
        r'|os\.environ\.get\("GSETTINGS", "gsettings"\)'
        r'|\[str\(exe\), "-NoProfile", "-NonInteractive", "-Command", "-"\]',
        "".join(dict(FILES)[name] for name in ALLOWED_PROGRAMS),
    )
    assert len(commands) == 4


def test_openrgb_is_started_from_python_in_one_place_after_the_checks():
    text = dict(FILES)["service/rgbhub/platforms/linux/openrgb.py"]
    assert STARTS_PROGRAM.findall(text) == ["os.execv"]
    body = text[text.index("def run() -> int:") :]
    check = body.index("reason = why_unsafe_to_start(folder, PROGRAM, how_to_scan(folder))")
    refuse = body.index(
        "    if reason:\n        print(reason, file=sys.stderr)\n        return 1\n"
    )
    assert check < refuse < body.index("os.execv(PROGRAM, [PROGRAM, *options])")
    assert '"--noautoconnect", "--config", str(folder)]' in body  # never its global config


def test_the_windows_platform_starts_only_its_own_programs():
    text = dict(FILES)["service/rgbhub/platforms/windows/__init__.py"]
    assert re.findall(r"\bsubprocess\.(?:run|Popen|call|check_\w+|getoutput)\b", text) == [
        "subprocess.run",  # in_virtual_machine
    ]
    assert '"$c = Get-CimInstance Win32_ComputerSystem; $c.Manufacturer; $c.Model"' in text
    launcher = dict(FILES)["service/rgbhub/platforms/windows/launcher.py"]
    assert re.findall(r"\bsubprocess\.(?:run|Popen|call|check_\w+|getoutput)\b", launcher) == [
        "subprocess.Popen",  # run_child for --once: the same command
        "subprocess.run",
        "subprocess.run",
    ]
    assert 'return [python, "-I", "-c", CHILD_CODE, *paths, *args]' in launcher


def test_the_update_layouts_start_programs_in_one_place():
    for name in ("gnome", "batocera", "windows"):
        text = dict(FILES)[f"service/rgbhub/updater/layouts/{name}.py"]
        assert re.findall(r"\bsubprocess\.\w+\(", text) == ["subprocess.run("], name
        assert "return subprocess.run(cmd, check=False, **kw)" in text
        assert "shell=True" not in text


def test_the_windows_updater_asks_powershell_one_question():
    text = dict(FILES)[WINDOWS_UPDATER]
    assert text.count("powershell.exe") == 1 and text.count("Get-CimInstance") == 1
    assert '["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ask]' in text
    assert (
        """        ask = (
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            "$ErrorActionPreference = 'Stop'; "
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
            "if ($p) { $p | Select-Object Name, ExecutablePath, CommandLine | ConvertTo-Json } "
            "else { 'none' }"
        )
"""
        in text
    )


def test_the_stable_updater_copy_only_runs_itself():
    text = dict(FILES)["service/rgbhub/updater/stable.py"]
    assert re.findall(r"\bsubprocess\.\w+\(", text) == ["subprocess.run("]
    assert (
        '[sys.executable, "-I", str(Path(folder) / "run.py"), "--platform", platform, "--check"]'
        in text
    )


def test_the_windows_helper_starts_only_powershell():
    text = dict(FILES)["helper/rgbhub_ram_helper_windows.py"]
    assert re.findall(r"\bsubprocess\.\w+\(", text) == ["subprocess.Popen("]
    assert "self._command or powershell_command()" in text


# --- the RAM's bus is root-only on the PC (install/71-rgbhub-ram-bus-lock.rules) ---------------

_LOCK = Path(__file__).resolve().parents[2] / "install" / "71-rgbhub-ram-bus-lock.rules"


def test_the_ram_bus_is_locked_to_root_by_udev():
    text = _LOCK.read_text().splitlines()
    rules = [line for line in text if line.strip() and not line.startswith("#")]
    assert len(rules) == 1
    rule = rules[0]
    assert (
        'SUBSYSTEM=="i2c-dev"' in rule and 'ATTR{name}=="SMBus*"' in rule
    )  # only the chipset's SMBus
    assert 'TAG-="uaccess"' in rule  # no access for the logged-in user (OpenRGB's rule adds it)
    assert 'MODE="0600"' in rule and 'GROUP="root"' in rule
    # after the rules that add "uaccess" (60-*) and before 73-seat-late.rules turns it into access
    assert 60 < int(_LOCK.name.split("-")[0]) < 73


def test_setup_installs_the_lock_and_takes_back_earlier_access():
    setup = (_LOCK.parent / "setup.sh").read_text()
    assert '71-rgbhub-ram-bus-lock.rules" /etc/udev/rules.d/' in setup
    assert "udevadm trigger --subsystem-match=i2c-dev" in setup
    assert "setfacl -b" in setup


def test_the_powershell_checks_see_what_they_forbid():
    patterns = dict((why, re.compile(p)) for p, why in FORBIDDEN)
    add_type = patterns["PowerShell compiling C# (Add-Type)"]
    dll_import = patterns["PowerShell / C# importing DLL functions (DllImport)"]
    for line in (
        "Add-Type -TypeDefinition $code",
        "add-type -AssemblyName System.Windows.Forms",
        'command = "Add-Type -Name X; ..."',
    ):
        assert add_type.search(line), line
    for line in ('[DllImport("inpoutx64.dll")]', "[dllimport('kernel32')] public static"):
        assert dll_import.search(line), line
    assert not add_type.search("Get-CimInstance Win32_ComputerSystem")
    assert not dll_import.search("ctypes.WinDLL")
    # ...and the scan reads the PowerShell files and Python files that feed PowerShell.
    names = {name for name, _ in FILES}
    assert "install/windows/finish-setup.ps1" in names
    assert "helper/rgbhub_ram_helper_windows.py" in names

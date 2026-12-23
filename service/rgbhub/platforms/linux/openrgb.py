# SPDX-License-Identifier: GPL-3.0-or-later
"""Case lights through an OpenRGB server, and keeping that server tame.

Limits OpenRGB to the hardware this project uses.

Left alone, OpenRGB probes for hundreds of kinds of device at startup,
including RAM modules. On the OMEN 45L that probing makes the RAM's control
bus stop responding until the next reboot (the RAM temperature sensors go
dead). So OpenRGB gets its own configuration folder in which every hardware
detector is switched off except the ones named in DETECTORS below.

Run as:  python -m rgbhub.platforms.linux.openrgb <config folder> [other OpenRGB.json ...]
Prints how many detectors it now knows about.

OpenRGB runs any detector its config does not name, so a newer OpenRGB with
new detectors could probe the RAM after all. The config is therefore tied to
the OpenRGB program it was made with:

    ... --record-program <config folder>   remember the installed OpenRGB (the installer does this)
    ... --check-program <config folder>    fail if OpenRGB has changed since, or the
                                           config has lost its detector list (run before each start)

install/openrgb-detector-scan.sh, which does the one full scan, runs `--prepare-scan
<config folder> <program>` before it and `--finish-scan` with what that printed and
OpenRGB's exit code after it: only a scan that wrote its list is recorded. It holds
the lock <config folder>/scan.lock all the while. Everything else here that writes to
that folder or starts OpenRGB takes the lock too, and refuses while a scan has it.

Konfusion starts the server with `--run`: writes the config (learning from
~/.config/OpenRGB too), makes the same check, and then becomes OpenRGB.
"""

import copy
import json
import os
import shlex
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path

from rgbhub.core.filelock import LockTimeout, locked

HOST = "127.0.0.1"
PORT = 6742
TIMEOUT_S = 2.0  # how long to wait for OpenRGB to answer a request

# The only OpenRGB hardware detectors left switched on.
# "HP Omen 30L" is OpenRGB's name for the 45L's case-light board.
DETECTORS = ("HP Omen 30L",)

PROGRAM = "/usr/bin/openrgb"  # what `--run` starts
CONFIG_FILE = "OpenRGB.json"
PROGRAM_STAMP = "openrgb-program"
BEFORE_SCAN = "OpenRGB.json.before-scan"
NO_CASE_LIGHTS = "openrgb-no-case-lights"  # the program a scan found not to know them
SCAN_LOCK = "scan"  # its lock file is scan.lock
TIMED_OUT = (124, 137)  # what `timeout` exits with (137: it had to kill OpenRGB)
CTRL_C = 130
PROC = Path("/proc")
SCAN_RUNS = (
    "An OpenRGB scan is running, so nothing was changed or started. It takes up to 2 minutes."
)

# OpenRGB 0.9 has a few hundred detectors. A config naming fewer than this
# has lost its list (never made, deleted, or rebuilt after it was corrupted),
# and OpenRGB would run every detector missing from it: a full scan, RAM
# included. install/install-user.sh uses the same number.
MIN_KNOWN_DETECTORS = 100


def connect():
    """Connect to the local OpenRGB server. Raises if it is not running.

    The returned client is what core/lights.py expects of a lighting client.
    """
    from openrgb import OpenRGBClient  # imported late: it is slow to load

    client = OpenRGBClient(HOST, PORT, "rgbhub")
    # The library waits up to 10 seconds for each answer by default, which
    # would freeze the service (and the LCD) if OpenRGB ever hung.
    client.comms.sock.settimeout(TIMEOUT_S)
    return client


def restrict_detectors(config: dict, keep: Iterable[str]) -> dict:
    """A copy of an OpenRGB config with only the `keep` detectors enabled."""
    keep = set(keep)
    result = copy.deepcopy(config)
    detectors = result.setdefault("Detectors", {}).setdefault("detectors", {})
    for name in set(detectors) | keep:
        detectors[name] = name in keep
    return result


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write_config(folder: Path, keep: Iterable[str], seeds: Iterable[Path] = ()) -> int:
    """Create or update OpenRGB.json in `folder`.

    OpenRGB runs any detector that is not listed in its config, so the more
    names we know, the better. `seeds` are other OpenRGB config files to
    learn detector names from. Returns how many detectors are now listed.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / CONFIG_FILE
    config = _read(path)
    detectors = config.setdefault("Detectors", {}).setdefault("detectors", {})
    for seed in seeds:
        for name in _read(seed).get("Detectors", {}).get("detectors", {}):
            detectors.setdefault(name, False)
    config = restrict_detectors(config, keep)
    path.write_text(json.dumps(config, indent=4, sort_keys=True))
    return len(config["Detectors"]["detectors"])


def program_fingerprint(program: str | None = None) -> str:
    """Identifies the installed OpenRGB without running it (running it probes hardware)."""
    path = program or shutil.which("openrgb")
    if not path:
        return "not installed"
    info = Path(path).resolve().stat()
    return f"{info.st_size}-{info.st_mtime_ns}"


def record_program(folder: Path, program: str | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PROGRAM_STAMP).write_text(program_fingerprint(program) + "\n")


def program_unchanged(folder: Path, program: str | None = None) -> bool:
    """True if OpenRGB is still the one the detector list was made for."""
    try:
        return (folder / PROGRAM_STAMP).read_text().strip() == program_fingerprint(program)
    except OSError:
        return False  # never recorded: the installer has not finished


def _detectors(folder: Path) -> dict:
    """The config's detector table in `folder`: name -> switched on."""
    try:
        detectors = _read(folder / CONFIG_FILE)["Detectors"]["detectors"]
    except (KeyError, TypeError):
        return {}
    return detectors if isinstance(detectors, dict) else {}


INSTALL_AGAIN = "Run install/install-user.sh again to repair that."


def why_unsafe_to_start(
    folder: Path, program: str | None = None, how: str = INSTALL_AGAIN
) -> str | None:
    """None if OpenRGB may be started with the config in `folder`; else why not, and
    `how` to repair it.

    Starting it in any other state would let it run detectors that are not
    switched off, which probes the RAM and jams its bus.
    """
    reason = _list_unusable(folder, program, how)
    if reason:
        return reason
    extra = sorted(name for name, on in _detectors(folder).items() if on and name not in DETECTORS)
    if extra:
        return f"OpenRGB's config in {folder} has other detectors on ({extra}). Not starting it."
    return None


def _list_unusable(folder: Path, program: str | None, how: str) -> str | None:
    """The part of why_unsafe_to_start that write_config cannot put right."""
    if scan_is_no_use(folder, program):
        return NO_USE
    if not program_unchanged(folder, program):
        return (
            "OpenRGB has been updated since RGB Hub was set up (or set-up never finished). "
            "Not starting it: a new version may probe the RAM. "
            f"{how}"
        )
    detectors = _detectors(folder)
    if len(detectors) < MIN_KNOWN_DETECTORS:
        return (
            f"OpenRGB's config in {folder} names only {len(detectors)} detectors; its list "
            "is lost. Not starting it: it would probe all other hardware, RAM included. "
            f"{how}"
        )
    return None


NO_USE = (
    "This OpenRGB does not know the case lights by the name RGB Hub uses "
    f"({', '.join(DETECTORS)}), so they stay off. "
    "Scanning again will not help: it takes a newer RGB Hub, or another OpenRGB."
)


def _no_use_note(program: str | None) -> str:
    # With the names: a newer RGB Hub may look for others.
    return f"{program_fingerprint(program)} {', '.join(DETECTORS)}\n"


def scan_is_no_use(folder: Path, program: str | None = None) -> bool:
    """Has a scan shown that this OpenRGB does not know the case lights?"""
    try:
        return (folder / NO_CASE_LIGHTS).read_text() == _no_use_note(program)
    except OSError:
        return False


def _running() -> list[str]:
    """Which of RGB Hub and OpenRGB run now."""
    found = set()
    for path in PROC.glob("[0-9]*/cmdline"):
        try:
            words = path.read_bytes().split(b"\0")
        except OSError:
            continue  # it has ended
        if words[0].rpartition(b"/")[2] == b"openrgb":
            found.add("OpenRGB")
        elif words[1:3] == [b"-m", b"rgbhub"]:
            found.add("RGB Hub")
    return sorted(found)


def why_no_scan(folder: Path, program: str) -> str | None:
    """None if the full scan may be done now, else why not."""
    if scan_is_no_use(folder, program):
        return NO_USE
    running = _running()
    if running:
        return (
            f"Not scanning: {' and '.join(f'{name} is running' for name in running)}, and would "
            "use the same hardware meanwhile.\n"
            "Switch RGB Hub and OpenRGB server (case lights) off first, in Konfusion's Settings, "
            "under Tools. Without Konfusion: systemctl --user stop rgbhub openrgb-server\n"
            "(OpenRGB's own window has to be closed too.) Then run this again."
        )
    return None


def _without_case_lights(config: dict) -> str:
    config = copy.deepcopy(config)
    for name in DETECTORS:
        config["Detectors"]["detectors"].pop(name, None)
    return json.dumps(config, indent=4, sort_keys=True)


def prepare_scan(folder: Path, program: str) -> str:
    """Before the full scan; returns what finish_scan needs to know of the program.

    Its exit code proves nothing: which ones are normal is not documented. The list does.
    OpenRGB adds the detectors its config does not name, but may leave a config alone
    that names them all. So the case lights' name is taken out: when it is back, OpenRGB
    has written its list. (A detector that is not named is on, as this one is to be.)"""
    config, saved = folder / CONFIG_FILE, folder / BEFORE_SCAN
    # `saved`: left by a scan that was ended. The other one: what the owner's own OpenRGB
    # knows need not be probed.
    seeds = [saved, Path.home() / ".config" / "OpenRGB" / CONFIG_FILE]
    write_config(folder, DETECTORS, seeds)
    os.replace(config, saved)
    config.write_text(_without_case_lights(_read(saved)))
    return program_fingerprint(program)


def finish_scan(folder: Path, program: str, before: str, status: int) -> str | None:
    """After the full scan: switch the new detectors off and record the program it was
    done with. If OpenRGB did not write its list, that is returned in words, and the
    config and the record are as they were."""
    config, saved = folder / CONFIG_FILE, folder / BEFORE_SCAN
    known = _detectors(folder)
    full = len(known) >= MIN_KNOWN_DETECTORS
    wrote = full and all(name in known for name in DETECTORS)
    # Nothing else writes it during a scan (see scan.lock), so a change is OpenRGB's.
    renamed = full and not wrote and config.read_text() != _without_case_lights(_read(saved))
    same_program = program_fingerprint(program) == before
    if wrote and same_program:
        write_config(folder, DETECTORS, [saved])
        (folder / PROGRAM_STAMP).write_text(before + "\n")
        saved.unlink()
        return None
    os.replace(saved, config)
    if renamed and same_program:
        (folder / NO_CASE_LIGHTS).write_text(_no_use_note(program))
        return f"{NO_USE}\nRestart the PC, because the RAM lights may be jammed now."
    if wrote or renamed:
        why = "OpenRGB was updated during the scan"
    else:
        ended = f"ended with exit code {status}"
        if status in TIMED_OUT:
            ended = "was stopped after 2 minutes"
        elif status == CTRL_C:
            ended = "was stopped with Ctrl-C"
        why = f"OpenRGB {ended} without writing its complete list of detectors"
    return (
        f"The scan failed: {why}. Nothing was recorded, so the case lights stay off.\n"
        "Restart the PC first, because the RAM lights may be jammed now. Then run this again."
    )


def scan_script() -> Path:
    """install/openrgb-detector-scan.sh of this version. An installed package is in the
    version's .venv, away from it; without a venv this is the checkout."""
    script = Path(sys.prefix).parent / "install" / "openrgb-detector-scan.sh"
    if script.is_file():
        return script
    return Path(__file__).resolve().parents[4] / "install" / "openrgb-detector-scan.sh"


def how_to_scan(folder: Path) -> str:
    """The one full hardware scan OpenRGB needs, which asks the owner first. Only a
    terminal can: nothing here ever starts it."""
    command = shlex.join(["bash", str(scan_script()), str(folder)])
    return (
        "Only the case lights are missing until then; everything else works.\n"
        "It takes one full hardware scan, which can jam the RAM lights (and the RAM's "
        "temperature sensors) until you restart the PC. When you are ready for that, "
        "switch RGB Hub and OpenRGB server (case lights) off in Konfusion's Settings, under "
        "Tools, and on again after the restart. While they are off, run this in a terminal; "
        f"it asks before it starts:\n{command}"
    )


def run() -> int:
    """Become the OpenRGB server if that is safe; else say why not and return 1."""
    config = Path.home() / ".config"
    folder = config / "rgbhub" / "openrgb"
    if not os.access(PROGRAM, os.X_OK):
        print(f"{PROGRAM} is not installed, so the case lights stay off", file=sys.stderr)
        return 1
    try:
        # The lock goes when this becomes OpenRGB: a server that kept it would be in the way
        # of the next start. A scan looks for a running OpenRGB after it has got the lock.
        with locked(folder / SCAN_LOCK):
            return _start_server(folder, [config / "OpenRGB" / CONFIG_FILE])
    except LockTimeout:
        print(SCAN_RUNS, file=sys.stderr)
        return 1


def _start_server(folder: Path, seeds: list[Path]) -> int:
    unusable = _list_unusable(folder, PROGRAM, how_to_scan(folder))
    if unusable:  # nothing is written for a start that is refused anyway
        print(unusable, file=sys.stderr)
        return 1
    write_config(folder, DETECTORS, seeds)
    reason = why_unsafe_to_start(folder, PROGRAM, how_to_scan(folder))
    if reason:
        print(reason, file=sys.stderr)
        return 1
    options = ["--server", "--server-host", HOST, "--noautoconnect", "--config", str(folder)]
    sys.stdout.flush()
    os.execv(PROGRAM, [PROGRAM, *options])
    return 0  # only in tests


def main(args: list[str]) -> int | str | None:
    """What the process is to exit with."""
    match args:
        case ["--run"]:
            return run()
        # These are the scan's own, which holds the lock.
        case ["--may-scan", folder, program]:
            return why_no_scan(Path(folder), program)
        case ["--prepare-scan", folder, program]:
            reason = why_no_scan(Path(folder), program)  # again: the owner took a while to answer
            if reason is None:
                print(prepare_scan(Path(folder), program))
            return reason
        case ["--finish-scan", folder, program, before, status]:
            return finish_scan(Path(folder), program, before, int(status))
        case ["--scan-is-no-use", folder]:
            return 0 if scan_is_no_use(Path(folder), PROGRAM) else 1
    folder = Path(args[1] if args[0].startswith("--") else args[0])
    try:
        with locked(folder / SCAN_LOCK):
            match args[0]:
                case "--record-program":
                    record_program(folder)
                case "--check-program":
                    return why_unsafe_to_start(folder)
                case _:
                    print(write_config(folder, DETECTORS, [Path(p) for p in args[1:]]))
    except LockTimeout:
        return SCAN_RUNS
    return None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

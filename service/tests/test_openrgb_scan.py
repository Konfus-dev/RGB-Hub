# SPDX-License-Identifier: GPL-3.0-or-later
"""OpenRGB's full hardware scan probes the RAM and jams its bus. It may
happen in one place only (install/openrgb-detector-scan.sh) and only when
the owner agrees. These tests run that script with a fake openrgb; the real
one is never started."""

import contextlib
import json
import os
import pty
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rgbhub.core.filelock import LockTimeout, locked
from rgbhub.platforms.linux import openrgb

REPO = Path(__file__).resolve().parents[2]
SCAN = REPO / "install" / "openrgb-detector-scan.sh"


# Adds what it knows and the config does not name, and writes only then, as OpenRGB does.
# MODE: how it ends. "Detector 1" to "Detector 200" were known before, "New" ones were not.
# MEANWHILE: a command that something else runs during the scan (its words and exit code
# go to "meanwhile"), before OpenRGB writes and after it.
FAKE_OPENRGB = """#!{python}
import json, os, signal, subprocess, sys, time
open({log!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
for fd in os.listdir("/proc/self/fd"):
    try:
        if "scan.lock" in os.readlink("/proc/self/fd/" + fd):
            open({log!r}, "a").write("has the lock\\n")
    except OSError:
        pass
if sys.argv[1] == "--server":
    sys.exit(0)
mode = os.environ.get("MODE", "good")
def meanwhile():
    if command := os.environ.get("MEANWHILE"):
        env = {{k: v for k, v in os.environ.items() if k != "MEANWHILE"}}
        done = subprocess.run(command, shell=True, env=env, capture_output=True, text=True)
        with open(os.environ["HOME"] + "/meanwhile", "a") as f:
            f.write(json.dumps([done.returncode, done.stdout + done.stderr]) + "\\n")
path = os.path.join(sys.argv[2], "OpenRGB.json")
if mode in ("crash", "timeout", "wait"):
    meanwhile()
    if mode == "timeout":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if mode != "crash":
        time.sleep(30)
    sys.exit(139)
try:
    config = json.load(open(path))
except OSError:
    config = {{}}
table = config.setdefault("Detectors", {{}}).setdefault("detectors", {{}})
known = ["HP Omen 30L"] + [f"Detector {{i}}" for i in range(1, 201)] + ["New RAM"]
if mode == "renamed":
    known[0] = "HP Omen 30L (new name)"
meanwhile()
if mode == "few":
    table.clear()
    known = known[:50]
if missing := [n for n in known if n not in table]:
    table.update(dict.fromkeys(missing, True))
    text = json.dumps(config)
    open(path, "w").write(text[: len(text) // 2] if mode == "half" else text)
meanwhile()
if mode == "replaced":
    open(__file__, "a").write("# updated meanwhile\\n")
sys.exit({{"crash late": 139, "odd code": 1}}.get(mode, 0))
"""


# `python -m rgbhub.platforms.linux.openrgb`, but the PC's programs and OpenRGB are not there.
AS_INSTALLED = """
import os, sys
from pathlib import Path
from rgbhub.platforms.linux import openrgb
assert sys.argv[1:3] == ["-m", openrgb.__name__]
text = Path(openrgb.__file__).read_text()
text = text.replace("\\"/usr/bin/openrgb\\"", repr(os.environ["OPENRGB"]))
text = text.replace("\\"/proc\\"", repr(os.environ["HOME"] + "/proc"))
del sys.argv[1:3]
exec(compile(text, openrgb.__file__, "exec"), {"__name__": "__main__"})
"""


@pytest.fixture
def fake(tmp_path):
    """A version's folder with the scan script, and a fake openrgb that records how it was
    called, first on PATH and named explicitly, so the real one cannot be reached."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "openrgb-calls"
    programs = {
        bin_dir / "openrgb": FAKE_OPENRGB.format(python=sys.executable, log=str(log)),
        # The real one, with one second for a scan that hangs.
        bin_dir / "timeout": '#!/bin/sh\nwhile [ "$1" != 120 ]; do shift; done; shift\n'
        'limit=60; [ "$MODE" = timeout ] && limit=1\n'
        'exec /usr/bin/timeout --foreground -k 1 $limit "$@"\n',
        tmp_path / "version/.venv/bin/python": "#!/bin/sh\n"
        f'PYTHONPATH="{REPO}/service" exec "{sys.executable}" -B -c \'{AS_INSTALLED}\' "$@"\n',
    }
    for path, text in programs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    (tmp_path / "version/install").mkdir()
    shutil.copy(SCAN, tmp_path / "version/install")
    (tmp_path / "proc").mkdir()
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "OPENRGB": str(bin_dir / "openrgb"),
        "HOME": str(tmp_path),
    }
    return env, log


def folder_of(env):
    return Path(env["HOME"]) / ".config/rgbhub/openrgb"


def command(env, *args):
    return ["bash", str(Path(env["HOME"]) / "version/install" / SCAN.name), *map(str, args)]


def module(env, *args):
    python = str(Path(env["HOME"]) / "version/.venv/bin/python")
    return [python, "-m", "rgbhub.platforms.linux.openrgb", *map(str, args)]


def scan(env, *args, stdin=subprocess.DEVNULL):
    return subprocess.run(
        command(env, *args), env=env, stdin=stdin, capture_output=True, text=True, timeout=60
    )


def calls(log):
    return log.read_text().splitlines() if log.exists() else []


def test_no_scan_without_anyone_to_ask(fake):
    env, log = fake
    result = scan(env, "/cfg")
    assert result.returncode != 0 and calls(log) == []
    assert "RAM" in result.stderr  # the owner is told why


def test_no_scan_without_a_folder(fake):
    env, log = fake
    assert scan(env, "", "--yes").returncode != 0 and calls(log) == []


def test_agreed_in_advance_it_scans_once_with_its_own_config(fake):
    env, log = fake
    folder = folder_of(env)
    assert scan(env, folder, "--yes").returncode == 0
    assert calls(log) == [f"--config {folder} --noautoconnect --list-devices"]


def answer_at_prompt(env, answer):
    main, terminal = pty.openpty()
    try:
        os.write(main, answer.encode() + b"\n")
        return scan(env, folder_of(env), stdin=terminal)
    finally:
        os.close(main)
        os.close(terminal)


@pytest.mark.parametrize("answer", ["", "y", "yes", "no", "SCAN"])
def test_anything_but_scan_at_the_prompt_stops(fake, answer):
    env, log = fake
    assert answer_at_prompt(env, answer).returncode != 0 and calls(log) == []


def test_typing_scan_at_the_prompt_scans(fake):
    env, log = fake
    assert answer_at_prompt(env, "scan").returncode == 0
    assert calls(log) == [f"--config {folder_of(env)} --noautoconnect --list-devices"]


@pytest.fixture
def updated(fake):
    """OpenRGB was updated: a list of 200 from the one before, and that one's record."""
    env, _ = fake
    folder = folder_of(env)
    folder.mkdir(parents=True)
    table = {f"Detector {i}": False for i in range(1, 201)} | {"HP Omen 30L": True}
    (folder / "OpenRGB.json").write_text(json.dumps({"Detectors": {"detectors": table}}))
    (folder / "openrgb-program").write_text("the one before\n")
    return env, folder


def table(folder):
    return json.loads((folder / "OpenRGB.json").read_text())["Detectors"]["detectors"]


@pytest.mark.parametrize("mode", ["good", "odd code", "crash late"])
def test_a_scan_that_wrote_its_list_is_recorded(updated, mode):
    """How it ends does not matter then: the list it wrote is what keeps the RAM safe."""
    env, folder = updated
    done = scan(env | {"MODE": mode}, folder, "--yes")
    assert done.returncode == 0, done.stderr
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None
    assert len(table(folder)) == 202 and table(folder)["New RAM"] is False
    assert sorted(p.name for p in folder.iterdir()) == [
        "OpenRGB.json", "openrgb-program", "scan.lock",
    ]  # fmt: skip


def test_a_scan_that_finds_nothing_new_is_a_good_one(updated):
    """OpenRGB writes its list only when a name was missing in it."""
    env, folder = updated
    assert scan(env, folder, "--yes").returncode == 0
    (folder / "openrgb-program").write_text("the one before\n")
    assert scan(env, folder, "--yes").returncode == 0
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None


@pytest.mark.parametrize("mode", ["crash", "timeout", "half", "few", "replaced"])
def test_a_scan_that_failed_is_said_and_never_recorded(updated, mode):
    """The old list has 200 names, but not the new OpenRGB's: it could probe the RAM."""
    env, folder = updated
    before = table(folder)
    done = scan(env | {"MODE": mode}, folder, "--yes")
    assert done.returncode != 0 and "Done" not in done.stdout
    assert (folder / "openrgb-program").read_text() == "the one before\n"
    assert table(folder) == before
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"])
    assert "case lights stay off" in done.stderr
    assert done.stderr.index("Restart the PC first") < done.stderr.index("run this again")
    words = {"crash": "139", "timeout": "2 minutes", "replaced": "updated during the scan"}
    assert words.get(mode, "list of detectors") in done.stderr
    # And then it works.
    assert scan(env, folder, "--yes").returncode == 0


def test_an_ended_scan_leaves_what_the_next_one_needs(updated, monkeypatch):
    """The PC froze in the middle of it."""
    env, folder = updated
    before = table(folder)
    monkeypatch.setattr(Path, "home", lambda: Path(env["HOME"]))
    openrgb.prepare_scan(folder, env["OPENRGB"])
    (folder / "OpenRGB.json").write_text("{ half")
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"])
    assert scan(env | {"MODE": "crash"}, folder, "--yes").returncode != 0
    assert table(folder) == before


def lock_is_free(folder):
    try:
        with locked(folder / "scan", timeout=0):
            return True
    except LockTimeout:
        return False


def meanwhile(env):
    lines = (Path(env["HOME"]) / "meanwhile").read_text().splitlines()
    return [json.loads(line) for line in lines]


@pytest.mark.parametrize("what", ["run", "write", "record"])
@pytest.mark.parametrize("mode", ["crash", "good"])
def test_nothing_else_writes_or_starts_openrgb_during_a_scan(updated, what, mode):
    """Konfusion tries a refused server again and again, also while the owner scans."""
    env, folder = updated
    before = table(folder)
    args = {"run": ["--run"], "write": [folder], "record": ["--record-program", folder]}[what]
    line = shlex.join(module(env, *args))
    done = scan(env | {"MODE": mode, "MEANWHILE": line}, folder, "--yes")
    assert len(meanwhile(env)) == (1 if mode == "crash" else 2)
    for code, said in meanwhile(env):
        assert code != 0 and "scan is running" in said and "Traceback" not in said
    assert not [c for c in calls(Path(env["HOME"]) / "openrgb-calls") if "--server" in c]
    if mode == "crash":
        assert done.returncode != 0 and table(folder) == before
        assert (folder / "openrgb-program").read_text() == "the one before\n"
    else:
        assert done.returncode == 0, done.stderr
        assert table(folder)["New RAM"] is False
        assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None


def test_a_second_scan_at_the_same_time_refuses(updated):
    env, folder = updated
    again = shlex.join(command(env, folder, "--yes"))
    done = scan(env | {"MEANWHILE": again}, folder, "--yes")
    assert done.returncode == 0, done.stderr
    assert all(code != 0 and "scan is running" in said for code, said in meanwhile(env))
    assert len(calls(Path(env["HOME"]) / "openrgb-calls")) == 1


@pytest.mark.parametrize("mode", ["good", "crash", "timeout"])
def test_the_lock_is_free_after_a_scan_and_openrgb_never_has_it(updated, mode):
    env, folder = updated
    scan(env | {"MODE": mode}, folder, "--yes")
    assert (folder / "scan.lock").exists() and lock_is_free(folder)
    assert "has the lock" not in calls(Path(env["HOME"]) / "openrgb-calls")


@pytest.fixture
def scanning(updated):
    """A scan that hangs, in a process group of its own; nothing of it is left afterwards."""
    env, folder = updated
    process = subprocess.Popen(
        command(env, folder, "--yes"),
        env=env | {"MODE": "wait"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        process_group=0,
    )
    try:
        assert wait_for(lambda: calls(Path(env["HOME"]) / "openrgb-calls"))
        yield process, env, folder
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=20)


def wait_for(what):
    end = time.monotonic() + 20
    while not what() and time.monotonic() < end:
        time.sleep(0.05)
    return what()


def test_ctrl_c_ends_the_scan_and_puts_everything_back(scanning):
    process, _, folder = scanning
    assert not lock_is_free(folder)
    os.killpg(process.pid, signal.SIGINT)
    _, said = process.communicate(timeout=20)
    assert process.returncode != 0 and "Ctrl-C" in said
    assert lock_is_free(folder)
    assert len(table(folder)) == 201 and not (folder / "OpenRGB.json.before-scan").exists()
    assert (folder / "openrgb-program").read_text() == "the one before\n"


def test_the_lock_is_held_as_long_as_openrgb_scans(scanning):
    """Also when only the script was ended; it goes with the last process."""
    process, _, folder = scanning
    process.kill()
    process.wait(timeout=20)
    assert not lock_is_free(folder)
    os.killpg(process.pid, signal.SIGKILL)
    assert wait_for(lambda: lock_is_free(folder))


def test_the_started_server_does_not_keep_the_lock(updated):
    """So nothing is in the way of starting it again; a scan looks for it by itself."""
    env, folder = updated
    assert scan(env, folder, "--yes").returncode == 0
    log = Path(env["HOME"]) / "openrgb-calls"
    log.unlink()
    for _ in range(2):
        done = subprocess.run(module(env, "--run"), env=env, capture_output=True, timeout=60)
        assert done.returncode == 0, done.stderr
    assert len(calls(log)) == 2 and all(c.startswith("--server") for c in calls(log))


def test_an_openrgb_that_does_not_know_the_case_lights_is_not_scanned_again(updated):
    env, folder = updated
    log = Path(env["HOME"]) / "openrgb-calls"
    done = scan(env | {"MODE": "renamed"}, folder, "--yes")
    assert done.returncode != 0 and "Scanning again will not help" in done.stderr
    assert "run this again" not in done.stderr
    assert (folder / "openrgb-program").read_text() == "the one before\n"
    # From then on that is said at once, by the server's log too, and nothing is scanned.
    assert "will not help" in openrgb.why_unsafe_to_start(folder, env["OPENRGB"], "SCAN")
    assert "SCAN" not in openrgb.why_unsafe_to_start(folder, env["OPENRGB"], "SCAN")
    done = scan(env, folder, "--yes")
    assert done.returncode != 0 and "will not help" in done.stderr and len(calls(log)) == 1
    no_use = module(env, "--scan-is-no-use", folder)
    assert subprocess.run(no_use, env=env, timeout=60).returncode == 0
    # Another OpenRGB may know them.
    with open(env["OPENRGB"], "a") as f:
        f.write("# newer\n")
    assert subprocess.run(no_use, env=env, timeout=60).returncode != 0
    assert scan(env, folder, "--yes").returncode == 0
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None


HUB = "/home/me/.local/share/rgbhub/current/.venv/bin/python\0-m\0rgbhub\0"
SERVER = "/usr/bin/openrgb\0--server\0"


def running(env, *cmdlines):
    for number, line in enumerate(cmdlines, 100):
        folder = Path(env["HOME"]) / "proc" / str(number)
        folder.mkdir()
        (folder / "cmdline").write_text(line)


@pytest.mark.parametrize(
    "line, name", [(HUB, "RGB Hub"), (SERVER, "OpenRGB")], ids=["hub", "server"]
)
def test_no_scan_while_rgb_hub_or_openrgb_runs(updated, line, name):
    """The hub sends to the RAM. It is not stopped: the owner is told how."""
    env, folder = updated
    before = table(folder)
    running(env, line)
    done = scan(env, folder, "--yes")
    assert done.returncode != 0 and calls(Path(env["HOME"]) / "openrgb-calls") == []
    assert f"{name} is running" in done.stderr
    assert "Konfusion's Settings, under Tools" in done.stderr
    assert "systemctl --user stop rgbhub openrgb-server" in done.stderr
    assert table(folder) == before
    # Said before the question, not after the answer.
    assert "Type 'scan'" not in answer_at_prompt(env, "scan").stderr


def test_other_programs_do_not_keep_the_scan_from_running(updated):
    env, folder = updated
    server = "/x/.venv/bin/python\0-m\0rgbhub.platforms.linux.openrgb\0--run\0"
    running(env, "/usr/bin/python3\0-I\0/usr/lib/rgbhub/rgbhub_helper.py\0", server, "")
    assert scan(env, folder, "--yes").returncode == 0


def test_the_scan_script_stops_nothing():
    code = [x for x in SCAN.read_text().splitlines() if not x.lstrip().startswith("#")]
    assert not re.search(r"\b(systemctl|kill|pkill|killall)\b", "\n".join(code))


def test_no_scan_without_openrgb(fake):
    env, _ = fake
    done = scan(env | {"OPENRGB": "/nowhere/openrgb"}, folder_of(env), "--yes")
    assert done.returncode != 0 and "/nowhere/openrgb is not installed" in done.stderr


def test_the_installer_scans_only_through_the_script():
    text = (REPO / "install" / "install-user.sh").read_text()
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert sum("openrgb-detector-scan.sh" in line for line in code) == 1
    # The flag is passed only when the owner gave --allow-detector-scan.
    assert "--allow-detector-scan) allow_scan=--yes ;;" in text
    assert 'openrgb-detector-scan.sh" "$orgb" $allow_scan; then' in text
    # What was scanned is checked and recorded there, in one place; here only a list
    # that needed no scan is.
    body = text[text.index("if (( known < 100 || rescan )); then") :]
    record = body.index("--record-program")
    assert body.index("detector-scan.sh") < body.index("\nelse\n") < record < body.index("\nfi\n")
    assert text.count("--record-program") == 1
    # The scan refuses while they run, and here they are ours to stop.
    stop = body.index("systemctl --user stop rgbhub.service openrgb-server.service")
    assert stop < body.index("detector-scan.sh")


# --- where the OpenRGB program is started, repo-wide ------------------------------

# Every place that runs the openrgb program, and why it cannot scan everything.
ALLOWED_LAUNCHES = {
    # The server, with its own config in which every detector but the case
    # lights is off; checked by --check-program first (test_openrgb.py).
    "systemd/openrgb-server.service",
    # The deliberate one-time scan, behind the owner's confirmation.
    "install/openrgb-detector-scan.sh",
}
LAUNCH = re.compile(r'(?:^|[\s;&|(=`])(?:/usr/bin/)?(?:openrgb|"\$openrgb"|"\$OPENRGB")\s+-')
SKIP_DIRS = {".git", ".venv", "__pycache__", "build", "dist"}


def launches():
    found = {}
    for path in REPO.rglob("*"):
        rel = path.relative_to(REPO)
        dirs = rel.parts[:-1]
        if not path.is_file() or set(dirs) & SKIP_DIRS or any(d.startswith(".") for d in dirs):
            continue
        if path.suffix in {".md", ".ko", ".compiled", ".pyc"} or rel.parts[:2] == (
            "service",
            "tests",
        ):
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for line in text.splitlines():
            if line.lstrip().startswith(("#", "//", "echo")):
                continue
            if LAUNCH.search(line):
                found.setdefault(rel.as_posix(), []).append(line.strip())
    return found


def test_openrgb_is_started_only_in_the_listed_places():
    found = launches()
    assert set(found) == ALLOWED_LAUNCHES, found
    scan_lines = found["install/openrgb-detector-scan.sh"]
    assert scan_lines == [
        "timeout --foreground -k 10 120 bash -c 'exec \"$@\" 9>&-' scan "
        '"$openrgb" --config "$folder" --noautoconnect --list-devices '
        ">/dev/null 2>&1 || status=$?"
    ]
    # Every start names a config folder: OpenRGB without one uses its global
    # config, where nothing is switched off.
    for lines in found.values():
        assert all("--config" in line for line in lines)


def test_the_launch_pattern_finds_launches():
    for line in (
        "openrgb --list-devices",
        "timeout 120 openrgb --config x",
        "ExecStart=/usr/bin/openrgb --server",
        'timeout 120 "$openrgb" --config "$folder"',
    ):
        assert LAUNCH.search(line), line
    for line in (
        "python -m rgbhub.platforms.linux.openrgb --check-program x",
        "openrgb-server.service",
    ):
        assert not LAUNCH.search(line), line

# SPDX-License-Identifier: GPL-3.0-or-later
"""OpenRGB's full hardware scan probes the RAM and jams its bus. It may
happen in one place only (install/openrgb-detector-scan.sh) and only when
the owner agrees. These tests run that script with a fake openrgb; the real
one is never started."""

import json
import os
import pty
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rgbhub.platforms.linux import openrgb

REPO = Path(__file__).resolve().parents[2]
SCAN = REPO / "install" / "openrgb-detector-scan.sh"


# Adds what it knows and the config does not name, and writes only then, as OpenRGB does.
# MODE: how it ends. "Detector 1" to "Detector 200" were known before, "New" ones were not.
FAKE_OPENRGB = """#!{python}
import json, os, sys
open({log!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
mode = os.environ.get("MODE", "good")
path = os.path.join(sys.argv[2], "OpenRGB.json")
if mode in ("crash", "timeout"):
    sys.exit(139)
try:
    config = json.load(open(path))
except OSError:
    config = {{}}
table = config.setdefault("Detectors", {{}}).setdefault("detectors", {{}})
known = ["HP Omen 30L"] + [f"Detector {{i}}" for i in range(1, 201)] + ["New RAM"]
if mode == "few":
    table.clear()
    known = known[:50]
if missing := [n for n in known if n not in table]:
    table.update(dict.fromkeys(missing, True))
    text = json.dumps(config)
    open(path, "w").write(text[: len(text) // 2] if mode == "half" else text)
if mode == "replaced":
    open(__file__, "a").write("# updated meanwhile\\n")
sys.exit({{"crash late": 139, "odd code": 1}}.get(mode, 0))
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
        # As the real one, but without the two minutes.
        bin_dir / "timeout": '#!/bin/sh\nshift\n"$@"\ncode=$?\n'
        '[ "$MODE" = timeout ] && exit 124\nexit $code\n',
        tmp_path / "version/.venv/bin/python": "#!/bin/sh\n"
        f'PYTHONPATH="{REPO}/service" exec "{sys.executable}" -B "$@"\n',
    }
    for path, text in programs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    (tmp_path / "version/install").mkdir()
    shutil.copy(SCAN, tmp_path / "version/install")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "OPENRGB": str(bin_dir / "openrgb"),
        "HOME": str(tmp_path),
    }
    return env, log


def scan(env, *args, stdin=subprocess.DEVNULL):
    script = Path(env["HOME"]) / "version/install" / SCAN.name
    return subprocess.run(
        ["bash", str(script), *args], env=env, stdin=stdin, capture_output=True, text=True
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
    folder = f"{env['HOME']}/cfg"
    assert scan(env, folder, "--yes").returncode == 0
    assert calls(log) == [f"--config {folder} --noautoconnect --list-devices"]


def answer_at_prompt(env, answer):
    main, terminal = pty.openpty()
    try:
        os.write(main, answer.encode() + b"\n")
        return scan(env, f"{env['HOME']}/cfg", stdin=terminal)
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
    assert calls(log) == [f"--config {env['HOME']}/cfg --noautoconnect --list-devices"]


@pytest.fixture
def updated(fake):
    """OpenRGB was updated: a list of 200 from the one before, and that one's record."""
    env, _ = fake
    folder = Path(env["HOME"]) / "cfg"
    folder.mkdir()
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
    done = scan(env | {"MODE": mode}, str(folder), "--yes")
    assert done.returncode == 0, done.stderr
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None
    assert len(table(folder)) == 202 and table(folder)["New RAM"] is False
    assert sorted(p.name for p in folder.iterdir()) == ["OpenRGB.json", "openrgb-program"]


def test_a_scan_that_finds_nothing_new_is_a_good_one(updated):
    """OpenRGB writes its list only when a name was missing in it."""
    env, folder = updated
    assert scan(env, str(folder), "--yes").returncode == 0
    (folder / "openrgb-program").write_text("the one before\n")
    assert scan(env, str(folder), "--yes").returncode == 0
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"]) is None


@pytest.mark.parametrize("mode", ["crash", "timeout", "half", "few", "replaced"])
def test_a_scan_that_failed_is_said_and_never_recorded(updated, mode):
    """The old list has 200 names, but not the new OpenRGB's: it could probe the RAM."""
    env, folder = updated
    before = table(folder)
    done = scan(env | {"MODE": mode}, str(folder), "--yes")
    assert done.returncode != 0 and "Done" not in done.stdout
    assert (folder / "openrgb-program").read_text() == "the one before\n"
    assert table(folder) == before
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"])
    assert "case lights stay off" in done.stderr
    assert done.stderr.index("Restart the PC first") < done.stderr.index("run this again")
    words = {"crash": "139", "timeout": "2 minutes", "replaced": "updated during the scan"}
    assert words.get(mode, "list of detectors") in done.stderr
    # And then it works.
    assert scan(env, str(folder), "--yes").returncode == 0


def test_an_ended_scan_leaves_what_the_next_one_needs(updated):
    """The PC froze in the middle of it."""
    env, folder = updated
    before = table(folder)
    openrgb.prepare_scan(folder, env["OPENRGB"])
    (folder / "OpenRGB.json").write_text("{ half")
    assert openrgb.why_unsafe_to_start(folder, env["OPENRGB"])
    assert scan(env | {"MODE": "crash"}, str(folder), "--yes").returncode != 0
    assert table(folder) == before


def test_no_scan_without_openrgb(fake):
    env, _ = fake
    done = scan(env | {"OPENRGB": "/nowhere/openrgb"}, f"{env['HOME']}/cfg", "--yes")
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
        'timeout 120 "$openrgb" --config "$folder" --noautoconnect --list-devices '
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

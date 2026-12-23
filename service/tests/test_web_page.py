# SPDX-License-Identifier: GPL-3.0-or-later
"""The settings page that Konfusion shows (frontends/web), and its schema."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from rgbhub.core.json_store import JsonSettings
from rgbhub.core.settings_schema import DEFAULTS, TABLE_VALUES, parse_default

REPO = Path(__file__).resolve().parents[2]
WEB = REPO / "frontends" / "web"
TOOL = REPO / "service" / "tools" / "make_settings_schema.py"
JS = REPO / "service" / "tests" / "js"
KINDS = {bool: "bool", int: "int", str: "str", list: "list", dict: "table"}


def schema():
    return json.loads((WEB / "settings-schema.json").read_text(encoding="utf-8"))


def test_schema_file_matches_settings_schema():
    done = subprocess.run([sys.executable, TOOL, "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    data = schema()
    assert data["version"] == 1
    assert list(data["keys"]) == list(DEFAULTS)  # so none that starts with "_"
    for key, default in DEFAULTS.items():
        spec = data["keys"][key]
        assert (spec["type"], spec["default"]) == (KINDS[type(default)], default), key
        assert spec.get("of") == KINDS.get(TABLE_VALUES.get(key)), key
    read_only = {key for key, spec in data["keys"].items() if spec.get("writable") is False}
    # Pictures the Default look names are read by the hub, so a page may not write it.
    assert read_only == {"status", "focused-app", "default-look"}
    limits = {
        key for key, spec in data["keys"].items() if (spec.get("min"), spec.get("max")) == (0, 100)
    }
    assert limits == {
        "lcd-brightness", "device-brightness", "device-speeds",
        "device-min-brightness", "device-max-brightness",
    }  # fmt: skip


def test_check_says_when_the_file_is_old(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("make_settings_schema", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    file = tmp_path / "settings-schema.json"
    assert tool.main(["--check"], file) == 1  # missing
    assert tool.main([], file) == 0 and tool.main(["--check"], file) == 0
    file.write_text(file.read_text().replace("fill", "fit"))
    assert tool.main(["--check"], file) == 1
    assert "make_settings_schema.py" in capsys.readouterr().out


def test_page_uses_only_kit_and_bridge():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "app.js").read_text(encoding="utf-8")
    style = (WEB / "style.css").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*src=\"([^\"]+)\"[^>]*></script>", html) == [
        "_kit/bridge-page.js", "_kit/kit.js", "app.js",
    ]  # fmt: skip
    assert html.count("<script") == 3 and "module" not in html
    assert re.findall(r"<link rel=\"stylesheet\" href=\"([^\"]+)\"", html) == [
        "_kit/kit.css", "style.css",
    ]  # fmt: skip
    for text in (html, script, style):
        for word in (
            "http:",
            "https:",
            "//cdn",
            "@import",
            "@font-face",
            "X-RGBHub-Token",
            "/api/",
        ):
            assert word not in text, word
    assert not re.search(r"<style|\sstyle=|\son\w+=", html)
    for word in (
        "fetch(", "XMLHttpRequest", "WebSocket", "localStorage", "innerHTML", "outerHTML",
        "insertAdjacentHTML", "document.write", "eval(", "import(", "Kit.logView",
    ):  # fmt: skip
        assert word not in script, word


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_manifest_page_and_schema_paths_exist(platform):
    data = tomllib.loads(
        (REPO / "install" / "konfusion" / platform / "rgbhub.toml").read_text(encoding="utf-8")
    )
    for path in (data["page"], data["settings"]["schema"]):
        assert (REPO / path).is_file()
        assert (REPO / path).parent == WEB  # the folder that is copied on Windows
    assert set(data["files"]["picture_keys"]) < set(schema()["keys"])


def konfusions_kits():
    """kit.js in a checkout of Konfusion's repo: $KONFUSION_TOOLSET if set; else the
    folder beside this one; else, until that one has a kit, its worktrees there."""
    named = os.environ.get("KONFUSION_TOOLSET")
    main = Path(named) if named else REPO.parent / "OS-Configs-And-Tools"
    others = [] if named else sorted(REPO.parent.glob("OS-Configs-And-Tools-*"))
    for roots in ([main], others):
        kits = [root / "Hub" / "konfusion" / "web" / "kit.js" for root in roots]
        if kits := [kit for kit in kits if kit.is_file()]:
            return kits
    return []


def kit_copy():
    """(the commit it was copied at, the kit) of the copy the Node tests use."""
    text = (JS / "konfusion-kit.cjs").read_text(encoding="utf-8")
    first, _second, _third, kit = text.split("\n", 3)
    return re.search(r"at ([0-9a-f]{7,40}) ", first)[1], kit


def test_kit_copy_is_konfusions():
    """The Node tests say nothing about the real page once the two differ."""
    commit, copy = kit_copy()
    kits = konfusions_kits()
    if not kits:
        pytest.skip(
            "no Konfusion checkout with a kit.js found (set KONFUSION_TOOLSET to one): "
            "the copy in service/tests/js/konfusion-kit.cjs was NOT compared"
        )
    assert any(kit.read_text(encoding="utf-8") == copy for kit in kits), (
        f"service/tests/js/konfusion-kit.cjs (from {commit}) differs from "
        f"{', '.join(map(str, kits))}: copy the kit again, below its first three lines"
    )


def test_node_tests_pass():
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH: the page's JavaScript tests did NOT run")
    tests = sorted(JS.glob("*.test.cjs"))
    assert tests
    for test in tests:
        # Run as a program, not with `node --test`: that starts another process for each
        # file, which would go on when this one is ended.
        done = subprocess.run(
            [node, "--max-old-space-size=512", "--test-reporter=tap", test],
            capture_output=True, encoding="utf-8", timeout=60,
        )  # fmt: skip
        assert done.returncode == 0, (done.stdout + done.stderr)[-20000:]
        assert int(re.search(r"^# pass (\d+)$", done.stdout, re.M)[1]) > 0


# --- pictures the page names -------------------------------------------------------------

OUTSIDE = ("../../secret.png", "secret.png", "~/secret.png", "./a/../../secret.png")


@pytest.mark.parametrize("name", OUTSIDE)
def test_picture_that_is_not_a_full_path_is_never_used(tmp_path, monkeypatch, name):
    """Konfusion lets a page save such a text (it checks full paths only). Opened, it
    would be looked for from the folder the hub happens to run in."""
    monkeypatch.chdir(tmp_path)
    file = tmp_path / "settings.json"
    look = json.dumps({"lcd-image": name, "lcd-fit": "fit"})
    file.write_text(json.dumps({"lcd-image": name, "auto-idle-image": name, "default-look": look}))
    settings = JsonSettings(file)
    assert settings.get("lcd-image") == settings.get("auto-idle-image") == ""
    assert parse_default(settings.get("default-look")) == {"lcd-fit": "fit"}


def test_picture_the_owner_saved_anywhere_is_still_used(tmp_path):
    file = tmp_path / "settings.json"
    chosen = str(tmp_path / "Pictures" / "cat.png")
    look = json.dumps({"lcd-image": chosen})
    file.write_text(
        json.dumps({"lcd-image": chosen, "auto-idle-image": chosen, "default-look": look})
    )
    settings = JsonSettings(file)
    assert settings.get("lcd-image") == settings.get("auto-idle-image") == chosen
    assert parse_default(settings.get("default-look")) == {"lcd-image": chosen}

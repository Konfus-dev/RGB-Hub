# SPDX-License-Identifier: GPL-3.0-or-later
"""Install one version by hand: what `install-user.sh --release` and `install-batocera.sh` run.

    python3 -I -c "$BOOT" <zip>/<top>/service --platform X --zip <zip> --sha <sha>
        [--root PATH] [--no-check]
    python3 -I -c "$BOOT" <checkout>/service --platform X --from-github [--root PATH] [--no-check]
    python3 -I install/konfusion/install.py   (Konfusion; on Windows konfusion-install.ps1:
        --platform X --managed --tree <verified files of the commit> --sha <commit> [--root PATH])

(`$BOOT` puts a `service` folder on `sys.path`: with `--zip` the snapshot's own,
inside the zip, so the code that installs is the code being installed.)

`--from-github` is for a copy without git history (it cannot name its own
commit): it asks GitHub for the newest `main`, downloads that commit's zip
with the updater's own GitHub code and installs it the same way; without a
network it fails rather than install something that could never update.

It unpacks the zip (a `git archive` of one commit) into `versions/<sha>/`,
prepares and checks it, makes it the active version and records it as the
installed commit in `update-state.json`, all through the updater's own Store
and layout, so the updater finds exactly what it would have made itself. It
does not restart the hub; the install scripts do that.

`--managed` is Konfusion's way: the same steps from a folder, but the version is only
on trial until Konfusion has seen it run (`python -m rgbhub.updater --confirm`, or
`--rollback`). It prints what Konfusion reads: `PROGRESS: <0-100>|<words>`, and
`ADMIN-ITEM: <item>|<why>` for what is left to do with admin rights, which it never
asks for itself. It starts and stops nothing. From then on RGB Hub's own updater stands
back on this PC, until it is installed on its own again.
"""

import argparse
import filecmp
import logging
import os
import sys
import tempfile
import zipfile
from pathlib import Path

from rgbhub.updater import MANAGED, UpdateError, is_sha, manifests, short
from rgbhub.updater.__main__ import PLATFORMS, LayoutMissing, load_layout
from rgbhub.updater.flow import way_back
from rgbhub.updater.github import GitHub
from rgbhub.updater.stable import can_go_back, refresh_updater_copy
from rgbhub.updater.store import Store

log = logging.getLogger("rgbhub.updater")


def install(
    store: Store,
    layout,
    zip_path: Path,
    sha: str,
    platform: str,
    check: bool = True,
    foreign_lock: bool = False,
) -> None:
    """Raises UpdateError if anything fails; the active version is then unchanged.
    `foreign_lock`: installing Windows' folder from Ubuntu, where a lock's pid is Windows'."""
    with store.locked(foreign=foreign_lock) as got:
        if not got:
            raise UpdateError("an update is running right now; try again in a minute")
        store.clean_partials()
        state = store.load()
        active = layout.current_commit()
        version = store.version_dir(sha)
        if not (active == sha and version.is_dir()):
            version = store.unpack(zip_path, sha)
        layout.prepare(version)
        if check and not layout.self_check(version):
            if active != sha:
                store.remove_version(sha)
            raise UpdateError(f"version {short(sha)} failed its self-check; nothing was changed")
        # Its updater must run before anything is switched (raises if it does not).
        refresh_updater_copy(version, store.root, platform)
        if (store.root / MANAGED).exists():  # installed on its own again
            (store.root / MANAGED).unlink()
            layout.managed = False
        layout.activate(version)
        previous = active if is_sha(active) else state["current"]
        if previous == sha or not (is_sha(previous) and store.version_dir(previous).is_dir()):
            previous = state["previous"] if state["previous"] != sha else None
        store.set_current(sha, previous=previous)
        store.forgive(sha)  # installed on purpose: give it another chance
        store.prune(keep=3)


def install_from_github(store: Store, layout, platform: str, gh=None, check: bool = True) -> str:
    """Install the newest `main` from GitHub; returns its commit id."""
    gh = gh or GitHub()
    sha = gh.latest("main")
    with tempfile.TemporaryDirectory(prefix="rgbhub-install-") as tmp:
        zip_path = Path(tmp) / f"{sha}.zip"
        gh.download(sha, zip_path)
        install(store, layout, zip_path, sha, platform, check=check)
    return sha


# ---- for Konfusion --------------------------------------------------------------


def progress(percent: int, words: str) -> None:
    print(f"PROGRESS: {percent}|{words}", flush=True)


def _files(tree: Path) -> list[Path]:
    """Every file of a tree, relative to it. Links are refused, as in a zip."""
    found = []
    for path in sorted(Path(tree).rglob("*")):
        if path.is_symlink():
            raise UpdateError(f"symlink in the new version: {path.name[:100]!r}")
        if path.is_file() and "__pycache__" not in path.parts:
            found.append(path.relative_to(tree))
    return found


def _holds(version: Path, tree: Path) -> bool:
    """Does the version folder still have every file of `tree` as it is there?"""
    try:
        return all(filecmp.cmp(tree / f, version / f, shallow=False) for f in _files(tree))
    except OSError:
        return False


def _unpack_tree(store: Store, tree: Path, sha: str, final: Path) -> None:
    """`tree` into `final`, through a zip and so through the Store's own way in."""
    with tempfile.TemporaryDirectory(prefix="rgbhub-install-") as tmp:
        zip_path = Path(tmp) / f"{sha}.zip"
        with zipfile.ZipFile(zip_path, "w", strict_timestamps=False) as zf:
            for name in _files(tree):
                zf.write(tree / name, f"rgbhub-{sha}/{name.as_posix()}")
        store.unpack(zip_path, sha, final)


def _make_version(store: Store, layout, tree: Path, sha: str) -> tuple[Path, bool]:
    """The version's folder, ready to run and checked, and whether it is new here.
    One that is there and good is taken as it is: that needs no network, and it may be
    running. One that is damaged is made again beside it, and stays until that is done."""
    version = store.version_dir(sha)
    there = version.is_dir()
    if there and _holds(version, tree) and layout.self_check(version):
        return version, False
    again = there or layout.current_commit() == sha
    folder = store.beside(sha) if again else version
    try:
        progress(15, "Unpacking the new version")
        _unpack_tree(store, tree, sha, folder)
        progress(25, "Installing its Python packages")
        layout.prepare(folder)
        progress(65, "Checking that it works")
        if not layout.self_check(folder):
            raise UpdateError(f"version {short(sha)} failed its self-check; nothing was changed")
    except Exception:
        if again:
            store.clean_partials()
        else:
            store.remove_version(sha)
        raise
    if again:
        try:
            store.swap_in(sha)
        except OSError as e:
            store.clean_partials()
            raise UpdateError(
                f"version {short(sha)} is damaged, but in use, so it was not replaced: {e}"
            ) from e
    return version, not again


def install_managed(
    store: Store, layout, tree: Path, sha: str, platform: str, plugins: Path | None = None
) -> list[tuple[str, str]]:
    """Install `sha` from Konfusion's verified folder and put it on trial. Returns the
    admin items still to do: (item, why). Anything raised: what was active still is,
    with its state and manifests."""
    if layout.paused():
        raise UpdateError(
            "the working copy is installed (install-user.sh --dev), which is left alone; "
            "install-user.sh --standalone --release ends that"
        )
    with store.locked(alive=getattr(layout, "pid_alive", None)) as got:
        if not got:
            raise UpdateError("an update is running right now; try again in a minute")
        progress(5, "Looking at what is installed")
        store.finish_swaps()  # left by a run that was ended
        store.clean_partials()
        layout.managed = True
        version, made = _make_version(store, layout, Path(tree), sha)
        try:
            texts = manifests.render(version, store.root, platform)
            # Its updater must run, and one that can go back must be there, before
            # anything is switched. One that can stays until this version is confirmed.
            refresh_updater_copy(
                version, store.root, platform, keep=lambda: can_go_back(store.root, platform)
            )
            _put_on_trial(store, layout, version, plugins, texts)
        except Exception:
            if made and layout.current_commit() != sha:  # (an undo that failed too)
                store.remove_version(sha)
            raise
        if layout.setup_missing():
            return [("rgbhub/setup", "its parts with admin rights are not installed yet")]
        changes = layout.privileged_changes(None, version)
        return [("rgbhub/refresh", ", ".join(changes))] if changes else []


def _put_on_trial(store: Store, layout, version: Path, plugins, texts: dict[str, str]) -> None:
    """Switch to `version`, with the way back noted first; undone if anything fails."""
    sha = version.name
    active = layout.current_commit()
    before, saved = store.load(), manifests.present(plugins, texts)
    marker = store.root / MANAGED
    was_managed = marker.exists()
    progress(85, "Switching to the new version")
    try:
        marker.touch()
        _note_way_back(store, active, sha)
        layout.activate(version)
        manifests.write(plugins, texts)
    except Exception as e:
        log.warning("switching to %s failed: %s", short(sha), e)
        if active is None:
            _undo("switching", layout.deactivate)
        elif active != sha:
            _undo("switching", layout.activate, store.version_dir(active))
        _undo("Konfusion's manifests", manifests.put_back, saved)
        if layout.current_commit() == active:
            _undo("the update state", store.save, before)
        # else `sha` still is the active one: the state goes on saying what to go back to.
        if not was_managed:
            _undo("the note that Konfusion updates it", marker.unlink, True)
        raise


def _undo(what: str, step, *args) -> None:
    """One step back. If it fails that is logged, and the others are still done."""
    try:
        step(*args)
    except Exception as e:
        log.warning("could not undo %s: %s", what, e)


def _note_way_back(store: Store, active: str | None, sha: str) -> None:
    state = store.load()
    pending = state["pending"]
    if active == sha:
        if pending is None or pending["sha"] != sha:  # it was good, and stays so
            old = state["previous"] if state["current"] == sha else state["current"]
            store.set_current(sha, previous=old if old != sha else None)
    else:
        old = way_back(store, active, sha)
        if old is None:
            store.set_current(sha, previous=None)
        else:
            older = [s for s in (state["current"], state["previous"]) if s not in (old, sha)]
            store.set_current(old, previous=older[0] if older else None)
            store.set_pending(sha, old)
    store.forgive(sha)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="rgbhub.updater.install", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--root", type=Path, help="install folder (default: the platform's)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--tree", type=Path, help="the version as a folder (with --managed)")
    source.add_argument("--zip", type=Path, help="the version as a zip (with --sha)")
    source.add_argument("--from-github", action="store_true", help="the newest main from GitHub")
    parser.add_argument("--managed", action="store_true", help="installed by Konfusion")
    parser.add_argument("--sha", help="the full commit id of the zip or folder")
    parser.add_argument("--no-check", action="store_true", help="skip the self-check")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="    %(message)s")
    if args.managed != bool(args.tree):
        print("--managed and --tree go together", file=sys.stderr)
        return 2
    if not args.from_github and not is_sha(args.sha):
        source = "--zip" if args.zip else "--tree"
        print(f"{source} needs --sha with a full commit id, not {args.sha!r}", file=sys.stderr)
        return 2
    sha = args.sha
    try:
        layout, root = load_layout(args.platform, args.root)
        store = Store(root)
        if args.managed:
            plugins = os.environ.get("KONFUSION_PLUGINS") or None
            todo = install_managed(store, layout, args.tree, sha, args.platform, plugins)
            for item, why in todo:
                print(f"ADMIN-ITEM: {item}|{why}", flush=True)
            progress(100, "RGB Hub is installed")
        elif args.from_github:
            sha = install_from_github(store, layout, args.platform, check=not args.no_check)
        else:
            install(store, layout, args.zip, sha, args.platform, check=not args.no_check)
    except (UpdateError, LayoutMissing, OSError) as e:
        what = short(sha) if sha else "from GitHub"
        print(f"Could not install RGB-Hub {what}: {e}", file=sys.stderr)
        return 1
    print(f"    RGB-Hub {short(sha)} installed in {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

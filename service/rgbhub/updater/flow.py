# SPDX-License-Identifier: GPL-3.0-or-later
"""One update check: is there a newer `main`? If so install, switch, verify, or roll back.

There is always a version to go back to: a new one is only activated while the
installed one's folder exists, and an activation is recorded as pending until
the restarted hub is seen healthy. A run that finds the installed commit bad,
or a pending activation that never finished (power cut, crash), goes back first.

Under Konfusion this check does nothing: Konfusion installs (install.py --managed) and
then calls `confirm` or `go_back`.
"""

import logging

from rgbhub.updater import MANAGED, RestartPutOff, UpdateError, is_sha, manifests, short
from rgbhub.updater.stable import refresh_updater_copy

log = logging.getLogger("rgbhub.updater")


def _installed(store, layout) -> str | None:
    """The active commit: what the layout says is running, else what we last recorded."""
    sha = layout.current_commit()
    if is_sha(sha):
        return sha
    return store.load()["current"]


def update_once(gh, store, layout, health_wait_s: int = 60) -> str:
    """Run one check. Returns "paused", "up-to-date", "not-ahead", "busy", "bad-commit",
    "updated", "rolled-back", "managed" or "failed".

    "paused": the layout says updating is switched off (`paused()`, optional;
    Ubuntu's `install-user.sh --dev`); nothing is read, fetched or changed.
    "managed": likewise, because Konfusion does the updating.

    Network and download problems log one line and return "failed" with the
    current version and the state file untouched; the next run tries again.
    Another run already in progress means "busy" and nothing is touched."""
    if (store.root / MANAGED).exists():
        log.info("Konfusion updates RGB Hub on this PC")
        return "managed"
    paused = getattr(layout, "paused", None)
    if paused is not None and paused():
        log.info("updates are paused")
        return "paused"
    try:
        with store.locked() as got:
            if not got:
                log.info("another update run is in progress")
                return "busy"
            return _update_once(gh, store, layout, health_wait_s)
    except UpdateError as e:
        log.warning("update check failed: %s", e)
        return "failed"


def _notify(layout, text: str) -> None:
    try:
        layout.notify(text)
    except Exception as e:
        log.warning("could not show notification: %s", e)


def _roll_back(store, layout, bad: str, target: str, active: bool = False) -> str:
    """Mark `bad` bad and switch back to `target`; the owner is told either way,
    but only once if it keeps failing. `active`: `target` is the active version
    already, only its hub was not started."""
    state = store.load()
    told = bad in state["bad"] and state["pending"] == {"sha": bad, "from": target}
    store.mark_bad(bad)
    store.set_pending(bad, target)
    went_back = f"RGB-Hub update {short(bad)} didn't start; went back to {short(target)}"
    try:
        if not active:
            layout.activate(store.version_dir(target))
            active = True
        layout.restart_hub()
    except Exception as e:
        # Pending stays recorded, so the next run tries going back again.
        log.warning("going back to %s failed: %s", short(target), e)
        if not active:
            text = (
                f"RGB-Hub update {short(bad)} didn't start, and going back to "
                f"{short(target)} failed too; see the log"
            )
        elif isinstance(e, RestartPutOff):
            text = f"{went_back}, but the hub that was there was left running: {e}"
        else:
            text = f"{went_back}, but the hub could not be started; see the log"
        log.warning(text)
        if not told:
            _notify(layout, text)
        return "failed"
    _went_back(store, bad, target)
    log.warning(went_back)
    _notify(layout, went_back)
    return "rolled-back"


def _went_back(store, bad: str, target: str) -> None:
    state = store.load()
    previous = None if state["previous"] in (target, bad) else state["previous"]
    store.set_current(target, previous=previous)  # also clears pending
    store.remove_version(bad)


def _finish_going_back(store, layout, bad: str, target: str) -> str | None:
    """`target` is active again, but its hub was not started then. Returns
    "rolled-back" if it is now, None to carry on with a normal check: a newer
    version is not held up by this.

    Only for a layout with `hub_is_back()` (Windows). The others' hub is started
    by the system itself; a restart could end one that runs well by now."""
    hub_is_back = getattr(layout, "hub_is_back", None)
    if hub_is_back is None:
        store.clear_pending()
        return None
    if hub_is_back():
        log.info("the hub runs again; going back to %s is finished", short(target))
        _went_back(store, bad, target)
        return None
    log.warning("the hub was not started after going back to %s; trying again", short(target))
    done = _roll_back(store, layout, bad, target, active=True)
    return done if done == "rolled-back" else None


def _recover(store, layout, current: str | None) -> str | None:
    """Go back if the installed commit is known bad or never passed its health check.

    Returns "rolled-back"/"failed" if it acted, None to carry on with a normal check
    (pending is then None, or a going back whose hub still does not start)."""
    state = store.load()
    pending = state["pending"]
    if pending is not None and pending["sha"] != current:
        if pending["from"] == current and pending["sha"] in state["bad"]:
            return _finish_going_back(store, layout, pending["sha"], current)
        store.clear_pending()  # died before the switch: nothing was activated
        pending = None
    if current is None:
        return None
    if pending is not None:
        target, why = pending["from"], "never passed its health check"
    elif current in state["bad"]:
        target, why = state["previous"] if state["current"] == current else None, "is marked bad"
    else:
        return None
    if not is_sha(target) or target == current or not store.version_dir(target).is_dir():
        log.warning("installed %s %s, but there is no version to go back to", short(current), why)
        store.mark_bad(current)
        store.clear_pending()
        return None
    log.warning("installed %s %s; going back to %s", short(current), why, short(target))
    return _roll_back(store, layout, current, target)


def _update_once(gh, store, layout, health_wait_s: int) -> str:
    store.clean_partials()
    current = _installed(store, layout)
    recovered = _recover(store, layout, current)
    if recovered is not None:
        return recovered
    look_for_hub = getattr(layout, "look_for_hub", None)
    if look_for_hub is not None:
        look_for_hub()

    latest = gh.latest("main")
    if latest == current:
        store.mark_checked()
        return "up-to-date"
    if latest in store.load()["bad"]:
        store.mark_checked()
        return "bad-commit"
    if current is None:
        raise UpdateError("installed commit unknown; not updating (can't tell newer from older)")
    if not gh.is_ahead(current, latest):
        log.info("main (%s) is not ahead of installed %s", short(latest), short(current))
        store.mark_checked()
        return "not-ahead"
    if layout.busy():
        log.info("update %s waits: busy", short(latest))
        return "busy"
    old = store.version_dir(current)
    if not old.is_dir():
        raise UpdateError(f"no folder for installed {short(current)} to go back to; not updating")

    log.info("updating %s -> %s", short(current), short(latest))
    zip_path = store.zip_path(latest)
    try:
        gh.download(latest, zip_path)
        new = store.unpack(zip_path, latest)
    finally:
        zip_path.unlink(missing_ok=True)

    layout.prepare(new)
    if not layout.self_check(new):
        store.mark_bad(latest)
        store.remove_version(latest)
        log.warning("update %s failed its self-check; skipping it", short(latest))
        return "failed"

    changes = layout.privileged_changes(old, new)
    if changes:
        log.info("update %s needs approval for: %s", short(latest), ", ".join(changes))
        layout.request_privileged(new, changes)

    unfinished = store.load()["pending"]
    store.set_pending(latest, current)
    try:
        layout.activate(new)
        layout.restart_hub()
        healthy = layout.hub_healthy(health_wait_s)
    except RestartPutOff as e:  # the old hub runs on; the next run tries this version again
        layout.activate(old)
        if unfinished:
            store.set_pending(unfinished["sha"], unfinished["from"])
        else:
            store.clear_pending()
        store.remove_version(latest)
        log.warning("update to %s put off: %s", short(latest), e)
        return "failed"
    except Exception as e:  # anything going wrong while switching means: go back
        log.warning("switching to %s failed: %s", short(latest), e)
        healthy = False
    if not healthy:
        return _roll_back(store, layout, latest, current)

    store.set_current(latest, previous=current)  # also clears pending
    store.prune(keep=3)
    text = f"RGB-Hub updated to {short(latest)}"
    log.info(text)
    _notify(layout, text)
    return "updated"


# ---- under Konfusion ----------------------------------------------------------


def way_back(store, active: str | None, sha: str) -> str | None:
    """The version to go back to should `sha` fail: the active one, or if that one is
    known bad (or is `sha`) the one it would have gone back to itself."""
    state = store.load()
    pending = state["pending"] or {"sha": None, "from": None}
    candidates = [active] if active != sha else []
    if active is None or pending["sha"] == active:
        candidates.append(pending["from"])
    candidates += [state["current"], state["previous"]]
    for old in candidates:
        if is_sha(old) and old != sha and old not in state["bad"]:
            if store.version_dir(old).is_dir():
                return old
    return None


def confirm(store, layout, commit: str | None, platform: str, plugins=None) -> str:
    """The active version ran well: what `hub_healthy` and `_update_once` do then."""
    active = layout.current_commit()
    if active is None:
        raise UpdateError("no version is active, so none can be confirmed")
    if commit is not None and commit != active:
        raise UpdateError(f"version {short(active)} is active, not {short(commit)}")
    state = store.load()
    pending = state["pending"]
    if pending is not None and pending["sha"] == active:
        previous = pending["from"]
    else:
        previous = state["previous"] if state["current"] == active else state["current"]
    store.set_current(active, previous=previous if previous != active else None)
    store.forgive(active)
    note = getattr(layout, "pending_notice", None)
    if note is not None:
        note()  # drops what is done by now
    store.prune(keep=3)
    refresh_updater_copy(store.version_dir(active), store.root, platform)
    return f"RGB Hub {short(active)} works and stays"


def go_back(store, layout, commit: str | None, platform: str, plugins=None) -> str:
    """Give up `commit` (default: the version on trial) and make the one before active.
    The hub is not touched, so this is `_roll_back` without the restart."""
    active = layout.current_commit()
    pending = store.load()["pending"]
    bad = commit or (pending["sha"] if pending else active)
    if not is_sha(bad):
        raise UpdateError("no version is on trial, so there is nothing to go back from")
    if active is not None and active != bad:
        target = active  # gone back already, or it was never switched to
        if pending is not None and pending["sha"] == active:
            return f"RGB Hub {short(active)} is active; {short(bad)} is not in use"
    else:
        target = way_back(store, active, bad)
        if target is None:
            raise UpdateError(f"there is no version to go back to from {short(bad)}")
    version = store.version_dir(target)
    texts = manifests.render(version, store.root, platform)
    store.mark_bad(bad)
    if target != active:
        store.set_pending(bad, target)
        layout.activate(version)
    manifests.write(plugins, texts)
    _went_back(store, bad, target)
    return f"RGB Hub went back to {short(target)}"

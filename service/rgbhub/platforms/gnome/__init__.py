# SPDX-License-Identifier: GPL-3.0-or-later
"""The hub on a GNOME desktop (developed on Ubuntu).

Devices: the OMEN PC (cooler LCD, case lights, RAM) and the IQUNIX keyboard.

What this platform chooses:
- settings:     ~/.config/rgbhub/settings.json, edited by hand or on the
                settings page that Konfusion shows; the page finds out what
                the hub is doing from ~/.local/state/rgbhub/status.json.
                Settings from when GNOME kept them (dconf) are taken over at
                the first start (gnome_migrate.py)
- case lights:  an OpenRGB server
- RAM lights:   the root helper, which asks the BIOS
- keyboard:     devices/iqunix_keyboard/via.py (a udev rule lets the owner open it)
- what is in focus: the app the GNOME Shell extension
                (frontends/gnome-shell) reports; its icon comes from the
                icon theme. With nothing in focus the LCD shows what is in
                ~/.config/rgbhub/lcd/ if anything, else the wallpaper, and
                the lights take that picture's main colour
- sleep/wake:   systemd-logind
"""

import argparse
import logging
from pathlib import Path

from gi.repository import GLib

from ...core import status_file
from ...core.hub import Hub
from ...core.json_store import JsonSettings
from ...core.lcd_folder import load_lcd_folder
from ...core.look import Looks, cover_lcd
from ...core.platform import Platform
from ...devices import build_all
from ..linux import openrgb
from ..linux.glib_runtime import GLibRuntime
from ..linux.hidraw import HidrawBus
from ..linux.ram import HelperRamBus
from . import focus, gnome_migrate, gnome_theme, gtk_icons, logind

log = logging.getLogger(__name__)

EXTENSION_UUID = "rgbhub@konfus-dev.github.io"

# The extension reports the focused app as soon as it is loaded. Silence for
# this long after start means it is most likely not loaded (it was left off
# twice: after the first install and after a rename), or that GNOME Shell
# still runs an older version's extension, which reported elsewhere, until the
# next login.
FOCUS_REPORT_WAIT_S = 180
FOCUS_REPORT_HINT = (
    f"After installing or updating RGB Hub, log out and back in once. "
    f"Is the GNOME Shell extension switched on? Check with: gnome-extensions info "
    f"{EXTENSION_UUID} (State should be ACTIVE); if not: gnome-extensions enable "
    f"{EXTENSION_UUID}, or run install/install-user.sh again, then log out and back in."
)

SAVE_AGAIN_MS = 5000  # how often to retry settings that could not be saved

# Auto mode leaves the normal look alone while one of these apps has focus.
# Konfusion shows our settings page: its owner wants to see what they change. GNOME
# shows its extensions' settings in the other two (once also this project's own).
AUTO_IGNORED_APPS = (
    "io.github.konfus_dev.Konfusion.desktop",
    "org.gnome.Shell.Extensions.desktop",
    "org.gnome.Extensions.desktop",
)


def default_settings_file() -> Path:
    return Path(GLib.get_user_config_dir()) / "rgbhub" / "settings.json"


def default_status_file() -> Path:
    return Path(GLib.get_user_state_dir()) / "rgbhub" / "status.json"


def default_focus_file() -> Path:
    """Where the extension writes (extension.js has the same path)."""
    return Path(GLib.get_user_runtime_dir()) / "rgbhub" / "focused-app"


def default_lcd_folder() -> Path:
    """Where the owner can put an animation or picture for the LCD to show
    when nothing is in focus (see core/lcd_folder.py)."""
    return Path(GLib.get_user_config_dir()) / "rgbhub" / "lcd"


def make_looks(theme, lcd_folder: Path) -> Looks:
    """Auto mode's looks: app icons from the icon theme the desktop names
    now, and the idle picture (the LCD folder, else the wallpaper, else the
    OS logo). `theme` is a gnome_theme.DesktopTheme."""

    def idle_picture():
        """What the owner put in the LCD folder; else the wallpaper; else
        the OS logo."""
        override = load_lcd_folder(lcd_folder, cover_lcd)
        if override is not None:
            return override
        wallpaper = theme.wallpaper()
        if wallpaper:
            try:
                return gtk_icons.draw_image_file(wallpaper)
            except Exception as error:  # GLib raises its own error types
                log.warning("Cannot use the wallpaper %s: %s", wallpaper, error)
        return gtk_icons.load_os_logo()

    return Looks(
        gtk_icons.load_app_icon,
        ignore=AUTO_IGNORED_APPS,
        # Another icon theme: other icons, other colours. Asked at each look,
        # never fixed at start (the service starts before the session's theme
        # is known, and app colours came from the wrong icons).
        version=lambda _app: gtk_icons.icon_theme_name(),
        load_idle=idle_picture,
        compose_idle=cover_lcd,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lcd-folder", type=Path, default=default_lcd_folder())
    parser.add_argument("--verbose", action="store_true", help="log more detail")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    settings_file = default_settings_file()
    try:
        gnome_migrate.migrate_once(settings_file, dump=gnome_migrate.dconf_dump)
    except gnome_migrate.MigrationError as error:
        # Running on the defaults would show other lights, and the first
        # setting saved would make a file and so end the taking over for good.
        log.error(
            "Not starting, because your settings from before %s could not be taken over "
            "(they are still in dconf, unchanged): %s. The next start tries again.",
            settings_file,
            error,
        )
        return 1
    runtime = GLibRuntime()
    settings = JsonSettings(settings_file)
    # Both before the devices are opened, which takes a while: what is saved meanwhile is
    # heard once the loop runs, and the last run's report is gone.
    stop_watching = runtime.watch_file(str(settings_file), settings.reload)
    detach_status = status_file.attach(settings, default_status_file())

    theme = gnome_theme.DesktopTheme()
    looks = make_looks(theme, args.lcd_folder)
    platform = Platform(
        "gnome",
        HidrawBus(),
        runtime,
        ram_bus=HelperRamBus(),
        case_lights=openrgb.connect,
    )
    focus_file = default_focus_file()
    hub = Hub(
        settings,
        build_all(platform),
        looks=looks,
        scheduler=runtime,
        # A file that is there already is a report: no need to wait for one.
        focus_report_wait_s=None if focus_file.exists() else FOCUS_REPORT_WAIT_S,
        focus_report_hint=FOCUS_REPORT_HINT,
    )
    stop_following = focus.watch(runtime, settings, focus_file)
    runtime.every(SAVE_AGAIN_MS, lambda: hub.repeat(settings.save_pending))
    hub.start()

    theme.on_change(hub.look_again)
    # Kept in a variable until we exit: the notifications stop once nothing
    # refers to the connection any more.
    sleep_watch = logind.watch_for_sleep(hub.on_sleep, hub.on_resume)
    log.info("RGB-Hub running (GNOME)")
    runtime.run_until_stopped()
    del sleep_watch
    stop_following()
    stop_watching()
    hub.stop()  # leaves the Default look on every device
    detach_status()
    settings.save_pending()
    return 0

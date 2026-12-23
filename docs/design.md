# Design

How RGB-Hub is put together, and why. For installing and
using it, see the [README](../README.md).

## Goals

- One program for every lit device ("hub"), each device behind the same
  small interface, so a new device is one more module.
- Put the owner's own images on the cooler LCD and keep them there.
- Set colour, effect and brightness for the case lights, the RAM sticks and
  the keyboard.
- One place for all of it: a page in Konfusion, with an Auto tab and a tab per
  device. The hub itself has no window and works without Konfusion.
- Run on Ubuntu (GNOME), Batocera and Windows from the same core, and make
  a new system one more folder that fills in a few named interfaces.
- Keep each installed copy up to date by itself, safely (see "Updates").
- When the hub stops, leave every device showing the owner's Default look.
- Settings return by themselves after a reboot.
- Easy to change later: one job per file, hardware numbers in one place,
  existing tools reused wherever one does the job.

## Things it deliberately does not do

- Send anything to the LCD beyond three known operations (claim,
  brightness, image frame). No firmware, no guessed commands.
- Talk to the RAM sticks over SMBus. On this board that jams the RAM's
  control bus until the next reboot (see "RAM lights" below).
- Run day-to-day code as root, apart from one small, single-purpose helper.
- Send the keyboard anything beyond three standard VIA commands (below).
  No firmware, no keymap writes, no vendor commands.

## Layers

```
 front ends                 platforms             core                      devices
 (what you touch)           (one per system)      (the behaviour)           (hardware)

 settings page or file --+
 GNOME Shell extension --+
                         +-> gnome/ -------+
 Batocera service switch |                 |
 and game hook ----------+-> batocera/ ----+--> Hub --> OmenPc ---------> LcdStreamer -> HidBus --------> cooler LCD
                         |                 |     |        |------------> Lights ------> OpenRGB or      case lights
                         +-> windows/ -----+     |        |                             case_board.py
                                                 |        \------------> RamLights ---> RamBus --------> RAM
                                                 \----> IqunixKeyboard -> Lights ------> HidBus --------> keyboard
```

`HidBus` and `RamBus` are the interfaces from `core/interfaces.py`; each
platform hands the core its own version (`platforms/linux/hidraw.py` or
`platforms/windows/hid.py` for USB, and so on; see "Platforms and
interfaces").

- **core** (`service/rgbhub/core/`) decides what each device should show.
  It imports no operating-system or hardware-library modules. The `Hub`
  (`hub.py`) owns the settings, auto mode, sleep and wake, the status
  report and the Default look; it tells each device what happened through
  the calls in `device.py`. `light_group.py` is the lights logic devices
  share (batching, fades and breathing, reconnecting). Everything is handed
  in: settings, a scheduler, the objects that reach hardware.
  `interfaces.py` describes those shapes.
- **devices** (`service/rgbhub/devices/`) are one module per product:
  `omen_pc.py` (LCD, case lights, RAM) and `iqunix_keyboard.py`. A device
  reads settings only through the hub (`hub.get`), which is what lets the
  hub show the Default look on the way out.
- **platforms** (`service/rgbhub/platforms/`) are the only place that
  knows about a particular system, one folder each (`gnome/`, `batocera/`,
  `windows/`), plus `linux/` for the code the two Linux ones share (USB
  devices, RAM writes, OpenRGB, the GLib event loop). Each system has a
  `main()` that picks the platform code to use, a settings store, timers,
  and a source for "what is in focus", and builds the `Hub` and its devices
  from them.
- **updater** (`service/rgbhub/updater/`) keeps an installed copy up to
  date. It is a separate program that uses only the standard library (see
  "Updates").
- **front ends** (`frontends/`) never touch hardware. A front end writes
  the settings listed in `core/settings_schema.py` and reads the `status`
  report; that list is the whole contract.

| | GNOME desktop | Batocera | Windows |
|---|---|---|---|
| Front end | A JSON file, written by Konfusion's settings page or by hand; the Shell extension reports the focused app | Service switch, game hook, a JSON file | The same JSON file, written by Konfusion's settings page or by hand |
| Settings store (`core/json_store.py`) | JSON file, `~/.config/rgbhub/settings.json` | JSON file | JSON file, `%APPDATA%\rgbhub\settings.json` |
| USB devices (`HidBus`) | hidraw (`linux/hidraw.py`) | hidraw | hidapi (`windows/hid.py`) |
| Case lights | OpenRGB server (`linux/openrgb.py`) | own driver (`case_board.py`) | own driver (`case_board.py`) |
| RAM lights (`RamBus`) | root helper over a socket | in-process (the service is root), if `acpi_call` exists | helper with full rights, reached over a local connection with a key (`windows/ram.py`) |
| In focus | the focused app (`gnome/focus.py`); its icon from the icon theme | the running game; its scraped artwork | the app in front (`windows/focus.py`); its icon from the program file, or from the Store app's package (`windows/icons.py`) |
| Idle look (nothing in focus) | the wallpaper and its main colour (`gnome/gnome_theme.py`) | the menu theme's background (`batocera/theme.py`) | the wallpaper Windows shows now, else the Windows logo (`windows/wallpaper.py`) |
| LCD override folder (`core/lcd_folder.py`) | `~/.config/rgbhub/lcd/` | `rgb-hub/` in the active theme | `%APPDATA%\rgbhub\lcd\` |
| Sleep/wake | systemd-logind | Batocera's suspend/resume hooks | Windows' power messages, heard by a hidden window (`windows/session.py`) |
| Timers, file watching (`Runtime`) | GLib (`linux/glib_runtime.py`) | GLib | `core/thread_runtime.py` (the standard library's asyncio loop) |
| Updates | systemd user timer | the service script's loop | a scheduled task |

A bug in a front end cannot stall hardware handling, and a new system does
not touch the core: it is one more folder in `platforms/`.

On the GNOME desktop the parts run as: the extension inside GNOME Shell,
the service and an OpenRGB server as systemd user units, and the RAM helper
as a socket-activated root unit. On Windows they run as three scheduled
tasks that start at sign-in: the hub and the updater with the owner's normal
rights, and the RAM helper with full rights.

## Platforms and interfaces

The core is handed everything that touches a system. The shapes it expects
are written down in `core/interfaces.py`:

| Interface | What it is for |
|---|---|
| `HidBus` and `HidPort` | Find a USB device (`HidMatch`: vendor, product, and optionally the usage page) and open it; write and read reports; say whether it was unplugged. A failure raises `OSError`. |
| `RamBus` | Send a batch of RAM register writes; say which sticks are there. |
| `Runtime` | Timers (`every`, `cancel`), file watching, `call_soon` (run something on the loop from any thread), `run_until_stopped`, `stop`. |
| `Settings` | `get`, `set`, `subscribe`. Where the front end's choices live and where `status` is written. |
| `Platform` (`core/platform.py`) | What a system gives the devices: its `HidBus`, `Runtime`, a `RamBus` if it has one, how to open the case lights, whether the LCD fades. |

`interfaces.py` also holds in-memory fakes (`FakeHidBus`, `FakeHidPort`)
for tests. `tests/test_contracts.py` runs one set of checks against every
real version of each interface that can run on the test machine, so a new
one is tested by adding it to that list.

**To add a system**, write `platforms/<name>/` with:

- a `HidBus`/`HidPort` for its USB access, and a `RamBus` if the RAM lights
  can work there (otherwise leave it out and the RAM is reported
  unavailable);
- a `Runtime` for its timers and event loop (`core/thread_runtime.py` is
  one that needs nothing system-specific);
- a `Settings` store (`core/json_store.py` already does a JSON file);
- the pieces for auto mode: a source for "what is in focus", an icon
  loader, an idle picture, and a `Looks(...)` built from them
  (`core/look.py`);
- sleep/wake calls to `hub.on_sleep` and `hub.on_resume`, and a stop that
  calls `hub.stop()`;
- a `main()` that builds a `Platform`, calls `devices.build_all(platform)`
  and starts the `Hub`; then list the system in `service/rgbhub/__main__.py`.

Nothing in `core/` or `devices/` changes. Reuse what another platform
already has: all three share the JSON store, Windows and Batocera the case
lights' own driver, and the two Linux platforms `linux/`.

## Adding a device

A device is one folder in `service/rgbhub/devices/` with the protocol code,
its model facts (zone and effect names, hidden zones) and a `device.py` that
fits `core/device.py`. The folder's `__init__.py` gives `DEVICE_ID` and
`build(platform)`. `build` takes what the system offers (its `HidBus`,
`RamBus`, ...) and returns the device, or `None` if this system cannot run
it. (Both devices today work everywhere, so neither returns `None` yet.)

Then two small edits:

- one line in `devices/__init__.py`, in `DEVICES`, which every platform
  builds its devices from;
- the id in `DEVICE_IDS` in `core/settings_schema.py` (a test checks that
  the two lists agree).

Each device describes itself in the `status` report (`label`, `icon`, whether it has an LCD, what is connected),
and the settings page builds its tabs from that, so no
front end needs a change. The one exception is EmuBox's Batocera menu: it
reads its list of devices only when Batocera starts, so it keeps a fixed list
and needs a one-line edit too.

## Cooler LCD

USB `03f0:7397` "LCD-PUMP", two HID interfaces. Only the vendor interface
(report descriptor starting `06 1a ff`) is used; the other is mouse-class
and must not be written to.

| Operation | Report | Meaning |
|---|---|---|
| `0x41` | ID 1, 64 bytes, byte 5 = 1 | Claim the screen. Repeated every second. |
| `0x6c` | ID 2, 1024 bytes, byte 12 = 0–100 | Brightness. |
| `0x6e` | ID 2, 1024 bytes | One chunk of a 480x480 JPEG: total length at bytes 4–5, chunk index at 8, chunk length at 9–10, up to 1013 data bytes from 11. |

The screen keeps the last frame it was sent (on the 45L it does not go
back to the OMEN logo by itself). The service re-sends the current image every 500 ms, the rate
HP's software uses for a still picture. When the picture changes, a short
burst of blended frames crossfades from the old one to the new
(`devices/omen_pc/lcd_fade.py`). Confirmed on firmware V3.05.024.

Protocol facts are from the notes in
[omen-led-lcd](https://github.com/Xedecimal/omen-led-lcd); none of its code
is used.

## Case lights

USB `103c:84fd` "HP TracerLED". OpenRGB drives it with its "HP Omen 30L"
driver. It reports seven zones; on the 45L only the front logo and the
three front fans have lights, so the other three are hidden
(`devices/omen_pc/model.py` (`HIDDEN_ZONES`)).

OpenRGB runs with its own configuration folder in which every detector
except that one is switched off (`platforms/linux/openrgb.py`). Its normal RAM
probing is what jams the RAM bus.

Plain colours and breathing are not left to the board. The service puts it
in "Direct" mode, where it shows whatever colours it is sent, and draws them
itself (`lights._Glow`):

- A colour change glides from the old colours to the new over 0.4 s.
- Breathing is a smoothly changing brightness (`lights.breath_level`), which
  is what makes the speed, dimmest and brightest sliders work. The board's
  own breathing always fades to black and has three fixed speeds.

Frames go out about 30 times a second, but only while something is fading
or breathing; the fast timer stops itself otherwise, so a steady colour
costs nothing. The board's other effects (Wave, Color Cycle, ...) are still
its own.

## RAM lights

The sticks are HP-branded Kingston Fury DDR5 (`HP60U40S8HA-16FRE`). They
speak the standard Kingston lighting registers, but on this board any
direct SMBus access to their light controllers (address `0x61`, `0x63`),
even a read, makes the whole RAM bus stop answering until reboot.

HP's OMEN Gaming Hub avoids that by asking the BIOS to deliver each
register write: WMI command `0x20009`, type `0x0A`, data
`[register, value, address]` with address `0xC0 + 2 * slot`. From Linux
that is ACPI method `\_SB.WMID.WMAA`, reached through the `acpi_call`
kernel module. Sent this way the sticks obey and the bus stays healthy.

Because only root can call ACPI methods, a root helper sits in between.
It was chosen over a custom kernel module (more to maintain) and over a
password prompt per change (unusable). The helper:

- runs from a root-owned copy in `/usr/local/lib/rgbhub/`, standard
  library only;
- listens on `/run/rgbhub-ram.sock`, which only the installing user can
  open;
- accepts one request, "write value V to register R of stick A", and
  checks A, R and V against fixed lists and that a stick is in that slot.

Register meanings come from HP's module and from OpenRGB's
`KingstonFuryDRAMController`.

On Windows the same rule holds: a helper with full rights is the only part
that reaches the BIOS, and it is the same helper's checks
(`helper/rgbhub_ram_helper.py`) with a different way to the BIOS. It asks
HP's WMI method `hpqBIntM.hpqBIOSInt128` (the same request as the Linux
ACPI call), which the BIOS provides itself, so removing OMEN Gaming Hub does
not take RAM lighting away. The helper (`helper/rgbhub_ram_helper_windows.py`,
standard library only) runs from `C:\Program Files\RGB-Hub\`, where only
administrators can write, so unprivileged code cannot swap it. The hub
reaches it over a local connection on `127.0.0.1` using the standard
library's `multiprocessing.connection`, which turns away anyone without the
key in `%LOCALAPPDATA%\rgbhub\ram-key` (readable only by the owner,
SYSTEM and administrators). Without the helper the RAM is reported
unavailable, as on Batocera without `acpi_call`.

Each write takes about 65 ms through the BIOS, so `devices/omen_pc/ram.py` remembers what
every register holds and sends only the ones that changed, on a worker
thread, newest request wins. A colour change is then about ten writes
instead of forty, and never delays the LCD or the case lights. The RAM
cannot fade smoothly at that speed; it switches in one step.

## Auto mode

Optional. On GNOME only the Shell knows which app has focus, so a small
extension writes its id (for example `firefox.desktop`; an empty line for
nothing) to `$XDG_RUNTIME_DIR/rgbhub/focused-app`, in a folder only the owner
can open that is gone after a restart. The service watches that file
(`platforms/gnome/focus.py`) and copies it into the `focused-app` setting.
Either may start first or go away: both make the folder, the service reads the
file at its start, and the extension keeps writing without it. Everything else happens in the service (`core/look.py`, with the icon lookup in `platforms/gnome/gtk_icons.py`): it finds the
app's icon in the current icon theme, picks the icon's most striking colour
(grouping pixels by hue, ignoring greys, then making the winner vivid enough
for LEDs), and builds an LCD picture of the icon on black. That colour
replaces every zone colour and the picture replaces the chosen LCD image
until focus moves on. Apps with no usable icon get the idle look, as when
nothing is in focus (on GNOME: the LCD folder, else the wallpaper, else the
OS logo, with that picture's main colour; `auto-idle-image` and
`auto-idle-colour` override it). While Konfusion's window, which shows the
settings page, or GNOME's extension settings has focus, the normal settings
show (`AUTO_IGNORED_APPS`), so that you see what you change.

On Windows the app in front is checked twice a second (`platforms/windows/focus.py`)
and its id is the program file's path, or the package family for a Store app.
Its icon is read out of the program file by the `icoextract` library (the
largest picture in it) or, for a Store app, from the logos its package
names in its manifest (`icons.py`). With nothing in focus the LCD shows the
LCD folder, else the wallpaper Windows is showing now, else a Windows logo
(`wallpaper.py`). RGB-Hub only reads the wallpaper; with Windows' own
Slideshow setting it changes by itself. The lock screen and Start
do not count as an app in front. While Konfusion's window is in front (that exact
title, on a `python.exe` or `pythonw.exe`) the normal settings show, as on GNOME.

## Sleep

The service holds a logind "delay" lock. Just before the computer sleeps it
turns the LCD, case lights and RAM off, then releases the lock. After
waking it sends every setting again, in case the hardware lost them.
On Batocera the menu's suspend and resume hooks send the same two messages.
On Windows a hidden window hears the power messages (`windows/session.py`);
it also hears sign-out and shutdown and stops the hub, so the Default look
is shown then too.

Those messages are not relied on. Every few seconds the service compares a
clock that counts through sleep with one that does not; a jump means the
computer slept, and everything is sent again whether or not anyone said so.
And if it was told "going to sleep" but is still running 45 seconds later,
it switches everything back on.

## Staying up

- **Ubuntu**: systemd restarts the service if it fails. It is tied to the
  OpenRGB server (`PartOf`), so they restart in an order in which OpenRGB can
  always reopen its port. OpenRGB is not started at all if the program has
  changed since `install-user.sh` last ran, because a new version may bring
  hardware detectors that the restricted config does not switch off.
- **Batocera**: the service script keeps the program running itself,
  restarting it after a crash with a growing pause.
- **Windows**: three scheduled tasks start at sign-in. The launcher
  (`windows/launcher.py`) starts the hub again unless it was asked to stop.
  With `launcher.py --once` it does not: it runs the hub once and passes its
  exit code on, for Konfusion, which restarts it itself. Konfusion can only end
  the launcher, so the hub holds a pipe to it and stops when that closes.
  Started again at once, it waits up to 15 seconds for the hub before it.
  Inside the WinBridge virtual machine, which boots this same Windows, none of
  it starts: the lights belong to the real PC.
- A settings file that cannot be read (half-saved, or with a typo) changes
  nothing: the last good settings stay in force, the problem is logged once,
  and the hub does not write to the file until it is repaired.
- The RAM helper only reports itself ready when the BIOS can be reached, so a
  missing `acpi_call` module shows as "RAM unavailable" rather than a RAM
  section that comes and goes.

## Settings

Every setting and its default is listed in `core/settings_schema.py`. They are
stored in a JSON file that holds only what differs from the defaults
(`core/json_store.py`). The front end writes; the service watches. The
`status` key goes the other way: the service reports as JSON what is
connected, the last image error, and the lighting devices with their
zones, effects and display names. It is kept in memory only; on GNOME and
Windows, where the settings page is in another program, `core/status_file.py`
copies it to `~/.local/state/rgbhub/status.json` or
`%LOCALAPPDATA%\rgbhub\status.json` (`{}` while the hub is not running, and from
its start until it has looked for its devices).

**The settings page** (`frontends/web/`) is a few files that Konfusion shows in
its window. The hub serves nothing. The page is built from Konfusion's own
controls (`_kit/`) and can only ask Konfusion for this tool's settings, status
and pictures. It shows what the hub reported last. While the hub is not running
nothing can be changed, and it follows again by itself once the hub is back.
Changes to a table setting are merged into the table as it is then, and there is
one save of a setting at a time: what changes meanwhile goes out in the next one.
Saving or loading the Default look waits for all of these, and is not asked for if
one failed. From the click until the hub is done nothing else can be changed.
After 15 seconds without that the page takes the request back, unlocks and says so,
and it also says so if the hub carries it out after all.

Konfusion checks every change against `settings-schema.json`, which
`service/tools/make_settings_schema.py` makes from `core/settings_schema.py`. The
page cannot write `status`, `focused-app` or `default-look`; for the last it asks
the hub, with `default-action`.

**Pictures.** The page must not get the hub to open just any file. It can only
save a full path that Konfusion knows: a picture it sent, which is in the
`pictures` folder next to the settings, or one the settings name already (chosen
before Konfusion, or written by hand; those keep working wherever they are). A
text that is not a full path, such as `../x.png`, gets past that check, so the
hub ignores it (`valid` in `core/settings_schema.py`), in the saved Default look
too.

Two programs write the settings file: the hub (the Default look, and clearing
a request) and Konfusion, for its page. Both hold a lock on
`settings.json.lock` while they read, change and replace the file
(`core/filelock.py`; Konfusion has the same code), so neither undoes the
other's change, and both keep entries they do not know. If another program
holds the lock for more than 2 seconds, or the file cannot be written, the
hub logs that, uses the new value, and saves it later (it tries at
each slow tick, every 5 seconds, and when it stops). If the file's own value
of that setting has changed by then, that one is newer and wins.

On GNOME the settings used to be in GSettings (dconf). At a start without
`settings.json`, `platforms/gnome/gnome_migrate.py` reads them with
`dconf dump` and writes the file, once: every value that GNOME would have
accepted, and none of `status`, `focused-app` and `default-action`. dconf is
only read, so going back to an older version finds the settings as they were.
A fingerprint of what was taken over is kept in the file (`_from-dconf`). If
dconf no longer matches it at a later start, the owner changed something in an
older version: that is taken over again if the settings in the file still match
the fingerprint, else the file is kept. A file without a fingerprint is never
touched, and with a file there, a dconf that cannot be read stops nothing.
If dconf or the settings folder fails at the first taking over, the hub logs why and does not start.
Running on the defaults would be worse: the first setting saved would create
the file, and the old settings would never be looked at again. systemd (or
Konfusion) starts it again; during an update, the updater goes back to the
version before.

## Updates

Each system keeps an installed copy that follows `main` on GitHub
(`Konfus-dev/RGB-Hub`). Your working copy (`~/Source/RGB-Hub`) is never
touched by it.

- **A separate program.** `python -m rgbhub.updater` uses only the standard
  library, so a broken hub version cannot break updating. It runs at
  start-up and then every hour: a systemd user timer on Ubuntu, a scheduled
  task on Windows, the service script's loop on Batocera.
- **It only goes forward.** It asks GitHub for the newest commit on `main`
  and applies it only if GitHub says it is ahead of the installed one.
  A commit that is older, or on another branch, is ignored.
- **Each version has its own folder**, `versions/<commit>/`, next to a
  `current` marker (a symlink on Ubuntu; a `current.txt` on Windows and
  Batocera, where the disk may not allow symlinks). A new version is
  downloaded and unpacked beside the old one, gets its libraries, and must
  pass `python -m rgbhub --self-check` (it imports everything the platform
  uses and builds the hub against fakes) before the marker moves. Then the
  hub restarts. The last few versions are kept.
- **Rollback.** If the restarted hub exits or crashes within a minute, the
  updater switches back to the previous version, remembers the bad commit
  and skips it until `main` moves on. It says so in its log and with a
  notification (on Windows only where Konfusion is installed).
  If the old version's hub cannot be started either, it says that instead,
  once. On Windows the next runs try again, unless the hub runs by then, and
  newer versions are still installed; elsewhere the system starts it. Where Windows does not say whether a process
  is the hub, the updater leaves it running and puts the update off.
- **When.** At once on Ubuntu and Windows (the lights show the Default look
  for a moment while the hub restarts). On Batocera only when no game is
  running.
- **Parts that run with full rights are never updated silently** on Ubuntu
  and Windows: the RAM helper, the udev rules and systemd units, the
  Windows setup scripts and scheduled-task definitions. Otherwise anyone
  who could push to the repository would get administrator rights on
  every machine. The updater runs with your normal rights, installs
  everything else, and asks you to approve that part: a notification and a
  password prompt (`pkexec`) on Ubuntu; on Windows it is noted in
  `pending-privileged.json` and the logs give the command to run as
  administrator. That admin step checks
  those files against GitHub's own copy before installing them. Batocera
  runs everything as root already, so it updates everything.
- **Settings are never changed by an update.** A new GNOME extension takes
  effect at the next login.
- **Developing on Ubuntu**: `bash install/install-user.sh --dev` runs the
  service straight from the working copy and pauses the updater;
  `--release` (the default) goes back to following `main`.

The first install on each system lays out the same folders, so the updater
needs no special case for it: `install-user.sh` on Ubuntu,
`install-batocera.sh` (and EmuBox's `rgb-hub` component) on Batocera,
`install-windows.sh` on Windows.

### Under Konfusion

Konfusion downloads and checks (signatures), and decides; RGB Hub's store and
layouts still do the switching. `install.py --managed` unpacks the checked files
into `versions/<commit>`, prepares and self-checks them, notes the way back as
`pending` and moves `current`. It starts nothing. Konfusion restarts the hub and
then runs the stable updater copy: `--confirm` after a good minute (records the
version, takes over its updater), or `--rollback` (marks it bad, moves
`current` back). Both may be repeated.

- A file `managed` in the install folder says that this is so. The updater's own
  timer or task then does nothing, and a layout leaves out what only the
  standalone hub needs (user units; the way to approve admin parts).
- The version to go back to is the one that was active, also if it was not
  confirmed yet, unless it is known bad: the same rule as Konfusion's own.
- The manifests (`install/konfusion/<system>/*.toml`, `@ROOT@` filled in) follow
  the active version, but only the ones that are there: the first are written by
  Konfusion's setup step, once the old way of starting has ended.
- On Windows the page and `launcher.py` are copied from the active version into
  the install folder, which is the folder Konfusion looks in.
- Admin work is only named (`ADMIN-ITEM:` lines): `rgbhub/setup` when the helper
  is missing, `rgbhub/refresh` when its files differ. Konfusion's elevated runner
  runs those scripts from its own checked copy, so nothing with full rights
  comes from a folder the owner can write to.

## Windows install

`install/install-windows.sh` runs on Ubuntu with `pkexec` and installs onto
the Windows partition. It first refuses unless Windows was shut down fully
(not hibernated, no Fast Startup, registry closed cleanly) and the WinBridge
virtual machine is not running. It mounts the partition writable only for
the copy, and always makes it read-only again, also when something fails.

It puts the RAM helper and Windows' embeddable Python in
`C:\Program Files\RGB-Hub\` (admin-writable only), and the hub, with its
libraries, in `%LOCALAPPDATA%\Programs\RGB-Hub\versions\<commit>\`, which the
owner can write, so the updater needs no elevation. It copies your Ubuntu
settings and pictures into `%APPDATA%\rgbhub\` once, only if Windows has
no settings yet, and leaves `RGB-Hub setup.cmd` in the Startup folder.

At the next Windows sign-in that file asks once for administrator rights
(UAC) and runs `finish-setup.ps1`, which:

- resets the permissions of the install folders;
- makes the key the hub and the RAM helper share;
- registers the three scheduled tasks;
- uninstalls OMEN Gaming Hub (for new accounts too) and switches off HP's
  OMEN and analytics services, noting their old start types so
  `uninstall.ps1` can put them back;
- starts the tasks and deletes the Startup entry.

Everything is logged to `%LOCALAPPDATA%\rgbhub\setup.log`. The scripts
refuse to follow a link or junction in the owner's folders, because they
run with full rights.

## Tested hardware

OMEN by HP 45L GT22-3xxx (board 8D2C), Ubuntu 26.04, GNOME Shell 50,
OpenRGB 0.9, LCD firmware V3.05.024. The same machine's Windows 11 is the
Windows target.

## Devices and their settings

Settings that belong to a whole device are tables keyed by the device's id
(`OMEN-PC`, `IQUNIX-KEYBOARD`): `device-enabled`, `device-brightness` and
`auto-devices`. Lighting settings (`device-modes`, `zone-colours`, speeds,
pulse range) stay keyed by the lighting device inside it (`HP Omen 30L`,
`RAM`, `IQUNIX MG65`). There is no stored "auto for everything" switch:
front ends show it as on when every device follows, and flipping it sets
them all.

Settings from OmenRGB-Controller are carried over on first start
(`settings_schema.migrate`; on GNOME read from its dconf folder if RGB-Hub's
own has nothing, on Batocera by moving the old folder), and the look the owner
had then becomes the first Default.

## IQUNIX keyboard

USB `320f:5055`, IQUNIX MG65. Its interface with usage page `0xFF60`,
usage `0x61` is VIA's raw HID (32-byte reports). It answers VIA protocol
11 and keeps its lights on the "RGB matrix" channel (3). `devices/iqunix_keyboard/via.py`
sends only:

| Command | Meaning |
|---|---|
| `0x07` custom set value | channel 3: brightness (1), effect (2), speed (3), colour as hue + saturation (4) |
| `0x08` custom get value | read one back (only used by hand so far) |
| `0x09` custom save | store the live look in the keyboard |

A set changes only what is shown; a save makes the keyboard keep it with
no program running. Saves are sent only when the hub stops. Only values
that changed are sent, and the hub draws nothing frame by frame on the
keyboard (no fades, no hub-drawn breathing): the keyboard's own effects do
the moving. The effects' names and numbers, and the brightness (0..9) and
speed (0..4) ranges, are from IQUNIX's VIA definition of the MG65
(`devices/iqunix_keyboard/mg65.py`).

On GNOME a udev rule (`install/70-rgb-hub.rules`) gives the logged-in user
the lighting interface only, not the ones that carry keystrokes.

## The Default look

`default-look` holds a copy of the look settings (`DEFAULT_KEYS`). Front
ends ask for "save" (current look -> Default) or "load" (Default -> current)
by writing `default-action`; the hub does it and clears the request.

When the hub stops cleanly it sets `hub.stopping`, from which point
`hub.get` answers from the Default and auto mode is off. Each device then
shows that at once (no fades; the RAM is waited for) and keeps it where the
hardware can: the keyboard saves it, the case board stays in direct mode
with the colours until it loses power. Breathing that the hub draws itself
would freeze mid-breath, so those lights are left steady instead. The LCD
keeps the last frame it gets, so the Default's picture is sent as the last
one. With no Default saved the hub stops with `factory_look()`: every light
steady purple at full brightness, and the bundled `core/pictures/on-stop.jpg`
(Spike) on the LCD.

The stop paths are SIGTERM from systemd (log-out, shutdown, reboot) and the
Batocera service's `stop`, which waits up to 10 s for the program to finish.
At shutdown on GNOME the root RAM helper is ordered to stop after the
user's session (`Before=user@UID.service`), so it is still there to deliver
the RAM's part.

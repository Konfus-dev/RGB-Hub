# RGB Hub on Windows

RGB Hub replaces HP's OMEN Gaming Hub on Windows. It drives two devices,
each of which can follow the app you are using or not: **OMEN-PC** (cooler
LCD, case lights, RAM) and **IQUNIX-KEYBOARD**. It is installed from
Windows: in a downloaded copy of RGB-Hub's `main`, run
`powershell -ExecutionPolicy Bypass -File install\windows\install.ps1` as
yourself (Windows asks once for administrator rights), or let
OS-Configs-And-Tools' `rgbhub` step do it. Details are in the
[main README](../../README.md#windows).

Where [Konfusion](https://github.com/Konfus-dev/OS-Configs-And-Tools) is
installed it starts, stops and updates RGB Hub, asks for administrator rights
itself, and has no use for the tasks "RGB-Hub" and "RGB-Hub update": the parts
about those below are for a PC without it. Its log of RGB Hub's admin work is in
Konfusion, not in `setup.log`.

## Using it

It starts by itself at every sign-in and has no icon or window of its own.
Its settings are in `%APPDATA%\rgbhub\settings.json`, which
[Konfusion](https://github.com/Konfus-dev/OS-Configs-And-Tools)'s page changes
for you and which you can edit by hand: the hub follows within a second or so
of the file being saved. It holds only what differs from the defaults; every
setting is listed in
[core/settings_schema.py](../../service/rgbhub/core/settings_schema.py). For
example:

```json
{
    "lcd-image": "C:\\Users\\me\\Pictures\\cat.jpg",
    "auto-devices": {"OMEN-PC": true, "IQUNIX-KEYBOARD": true}
}
```

(In this file every `\` in a path is written twice, and a picture needs its full
path.) With a mistake in it the
hub keeps the settings it had, says so in `hub.log`, and does not write to the
file until it is repaired.

Whenever RGB Hub stops (sign-out, shutdown, an update) every device is put
back to the Default look.

**Coming from a version with the icon by the clock:** your settings are kept.
A settings window that was open during the update only says that RGB Hub is
not running; close it.

### Stopping it

In PowerShell; it starts again at the next sign-in:

```powershell
$hub = (Get-Content "$env:LOCALAPPDATA\rgbhub\runtime.json" | ConvertFrom-Json).pid
taskkill /PID $hub
```

To start it again before that: `schtasks /Run /TN RGB-Hub`.

### Auto mode

With auto mode on, the app in front decides the look: the LCD shows its
icon and the lights and keyboard take the icon's main colour. The icon is
read from the program file, or from the logos of a Store app. With nothing
in front, the LCD shows what is in `%APPDATA%\rgbhub\lcd\` if anything is
there (one picture, an animated file, or JPEG frames; see the main README),
otherwise your current wallpaper, otherwise a Windows logo. RGB Hub only
reads the wallpaper; use Windows' own Slideshow setting to change it.
While Konfusion's window has focus, your normal settings show.

The LCD and lights go dark when the PC sleeps and come back when it wakes.

## Where things are

| What | Where |
|---|---|
| Your settings and the LCD folder | `%APPDATA%\rgbhub\` |
| Logs: the hub (`hub.log`), the launcher (`launcher.log`), the updater (`updater.log`), setup (`setup.log`), the RAM helper (`ram-helper.log`) | `%LOCALAPPDATA%\rgbhub\` |
| What the hub sees now (`{}`: not running) | `%LOCALAPPDATA%\rgbhub\status.json` |
| The program (one folder per version) | `%LOCALAPPDATA%\Programs\RGB-Hub\versions\` |
| The RAM helper and setup scripts (administrators only) | `C:\Program Files\RGB-Hub\` |

If something does not work, start with `hub.log`. Settings start as the
defaults (the install from Ubuntu copies Ubuntu's once); after that Windows
and Ubuntu each keep their own.

## Updates

The "RGB-Hub update" task looks at `main` on GitHub at sign-in and then every
hour. A newer version is installed beside the old one, checked, and then the
hub restarts (the devices show the Default look for a moment). If the new
version does not start, the old one comes back. `updater.log` says so,
and with Konfusion a notification too.
Your settings are never changed.

The RAM helper and the setup scripts run with full rights, so they are never
updated silently. If a new version changes them, everything else is updated,
and what is left is noted in `%LOCALAPPDATA%\rgbhub\pending-privileged.json`.
**Nothing on the screen tells you**; `updater.log` and, at each start,
`hub.log` have the exact command. Run it in a PowerShell window opened with
"Run as administrator":

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Program Files\RGB-Hub\install\windows\approve-privileged.ps1" -From "C:\Users\<you>\AppData\Local\Programs\RGB-Hub\versions\<commit>"
```

It checks those files against GitHub's own copy and installs them. Until
then the old helper keeps working.

## Uninstall

Open PowerShell as administrator and run:

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Program Files\RGB-Hub\install\windows\uninstall.ps1"
```

It removes the three scheduled tasks (RGB-Hub, RGB-Hub update, RGB-Hub RAM),
the program folders and the logs, and sets HP's OMEN and analytics services
back to how they were before setup. Your settings stay in
`%APPDATA%\rgbhub\` unless you add `-RemoveSettings`. OMEN Gaming Hub itself
comes back only if you install it again from the Microsoft Store.

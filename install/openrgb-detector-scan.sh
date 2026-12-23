#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The one full OpenRGB hardware scan, run by install-user.sh when OpenRGB's
# list of detectors is missing or OpenRGB has been updated:
#
#     bash install/openrgb-detector-scan.sh <OpenRGB config folder> [--yes]
#
# Where Konfusion runs RGB Hub, the log of its OpenRGB server gives this
# command to the owner.
#
# OpenRGB only writes down the names of its detectors after running them
# all once; after that, every one but the case-light board is switched off.
# That one run probes the RAM too, which on the OMEN 45L jams the RAM's
# control bus until the next reboot. So it never happens without the
# owner's say-so: typed at the prompt, or --yes (install-user.sh passes it
# for --allow-detector-scan).
#
# It refuses while RGB Hub or OpenRGB runs, which would use the same hardware
# meanwhile. It stops neither: that is for the owner (or install-user.sh).
#
# This is the only place in the project that runs OpenRGB without its
# detector list. Nothing here runs as root.
set -euo pipefail

folder="${1:-}"
if [[ -z "$folder" ]]; then
    echo "Usage: bash install/openrgb-detector-scan.sh <OpenRGB config folder> [--yes]" >&2
    exit 2
fi
openrgb="${OPENRGB:-/usr/bin/openrgb}"  # the one the server is started from
python="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.venv/bin/python"
for needed in "$openrgb" "$python"; do
    if [[ ! -x "$needed" ]]; then
        echo "Not scanning: $needed is not installed." >&2
        exit 1
    fi
done

cat >&2 <<'EOF'

    OpenRGB needs one full hardware scan (about 30 seconds) so that RGB Hub
    can switch off every detector except the case lights. The scan also
    probes the RAM: on the OMEN 45L that jams the RAM's control bus, so the
    RAM temperature sensors (and RAM lights) may stop until you reboot.
    Reboot once it is done.

EOF

if [[ "${2:-}" != --yes ]]; then
    if [[ ! -t 0 ]]; then
        echo "Not scanning: nobody to ask. Run this in a terminal, or pass" >&2
        echo "--allow-detector-scan to install-user.sh to agree in advance." >&2
        exit 1
    fi
fi

# One scan at a time, and no server is started and no list written meanwhile
# (platforms/linux/openrgb.py takes the same lock). This shell holds it to the
# end, and `timeout` as long as OpenRGB runs, should this shell be ended.
mkdir -p "$folder"
exec 9>>"$folder/scan.lock"
if ! flock -w 3 9; then
    echo "Another OpenRGB scan is running. Wait for it: it takes up to 2 minutes." >&2
    exit 1
fi
settings=("$python" -m rgbhub.platforms.linux.openrgb)
"${settings[@]}" --may-scan "$folder" "$openrgb"

if [[ "${2:-}" != --yes ]]; then
    read -r -p "Type 'scan' to run it now, anything else to stop: " answer
    if [[ "$answer" != scan ]]; then
        echo "Stopped; nothing was scanned." >&2
        exit 1
    fi
fi

# Only a scan that wrote its list is recorded, however it ended (see prepare_scan).
# Ctrl-C ends OpenRGB, and what follows still puts everything back. (Not every
# `timeout` tells it from a scan that took too long.)
ctrl_c=
trap 'ctrl_c=130' INT
before="$("${settings[@]}" --prepare-scan "$folder" "$openrgb")"
status=0
timeout --foreground -k 10 120 bash -c 'exec "$@" 9>&-' scan "$openrgb" --config "$folder" --noautoconnect --list-devices >/dev/null 2>&1 || status=$?
"${settings[@]}" --finish-scan "$folder" "$openrgb" "$before" "${ctrl_c:-$status}"
echo "Done: the case lights can be used. Restart the PC soon; the RAM lights may be jammed until then."
echo "If you switched RGB Hub off for this, switch it on again after the restart."

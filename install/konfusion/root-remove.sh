#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The admin item rgbhub/remove: takes away what install/setup.sh put outside the
# user's own folders. Safe to run again. These stay:
# - OpenRGB and acpi_call (packages; other programs may use them);
# - the kernel module setup.sh loads at every boot for OpenRGB (monitor
#   brightness needs it too);
# - the rule that keeps programs off the RAM's bus: it protects the RAM from
#   any RGB program, and does nothing else.
set -euo pipefail

if [[ ${KONFUSION_ELEVATED:-} != 1 ]]; then
    echo "Only Konfusion's admin helper runs this. By hand: see Uninstall in the README" >&2
    exit 2
fi

echo "PROGRESS: 10|Stopping the RAM lights helper"
systemctl disable --now rgbhub-ram.socket rgbhub-ram.service 2>/dev/null || true
echo "PROGRESS: 50|Removing it"
rm -f /etc/systemd/system/rgbhub-ram.socket /etc/systemd/system/rgbhub-ram.service
rm -rf /etc/systemd/system/rgbhub-ram.service.d /usr/local/lib/rgbhub
rm -f /etc/modules-load.d/rgbhub-acpi-call.conf
systemctl daemon-reload
echo "PROGRESS: 80|Taking back the access to the cooler screen and keyboard"
rm -f /etc/udev/rules.d/70-rgb-hub.rules
udevadm control --reload
udevadm trigger --subsystem-match=hidraw
echo "Kept: OpenRGB with its kernel module, and the rule that keeps programs off the RAM's bus."

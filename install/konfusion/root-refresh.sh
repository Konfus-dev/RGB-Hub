#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The admin item rgbhub/refresh: root-setup.sh without installing or upgrading
# packages, for a version that changed the RAM helper, its units or the udev rules.
set -euo pipefail
exec bash "$(dirname "${BASH_SOURCE[0]}")/root-setup.sh" --no-apt

#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The admin item rgbhub/setup, which Konfusion's admin helper runs as root from
# the files of a commit it checked itself: this folder's own install/setup.sh,
# with its steps told as progress. For the user in KONFUSION_USER.
# (root-refresh.sh passes --no-apt.)
set -euo pipefail

if [[ ${KONFUSION_ELEVATED:-} != 1 ]]; then
    echo "Only Konfusion's admin helper runs this. By hand: sudo bash install/setup.sh" >&2
    exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DEBIAN_FRONTEND=noninteractive  # nobody is there to answer a package's questions

percent=0
bash "$here/../setup.sh" "$@" 2>&1 | while IFS= read -r line; do
    if [[ $line == "==> "* ]]; then
        percent=$((percent < 90 ? percent + 12 : percent))
        echo "PROGRESS: $percent|${line#==> }"
    else
        printf '%s\n' "$line"
    fi
done

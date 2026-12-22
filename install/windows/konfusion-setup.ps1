# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/setup, run by Konfusion's admin helper from the files of a
commit it checked itself: Python and the RAM helper into C:\Program Files\RGB-Hub,
the "RGB-Hub RAM" task, OMEN Gaming Hub and HP's OMEN services off. All of it is
finish-setup.ps1 beside this file, which says more.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
if ($env:KONFUSION_ELEVATED -ne '1') {
    Write-Host 'Only Konfusion''s admin helper runs this.'
    exit 2
}
& "$PSScriptRoot\finish-setup.ps1" -FirstInstall -Managed
exit $LASTEXITCODE

# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/refresh, run by Konfusion's admin helper from the files of a
commit it checked itself: the RAM helper and setup scripts of an update into
C:\Program Files\RGB-Hub. See konfusion-setup.ps1.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
if ($env:KONFUSION_ELEVATED -ne '1') {
    Write-Host 'Only Konfusion''s admin helper runs this.'
    exit 2
}
& "$PSScriptRoot\finish-setup.ps1" -HelperOnly -Managed
exit $LASTEXITCODE

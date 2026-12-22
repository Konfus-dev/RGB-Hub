# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/remove, run by Konfusion's admin helper: the RAM helper with its
task and folder go, and HP's services are put back. The owner's own folders are left
to Konfusion. All of it is uninstall.ps1 beside this file.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
& "$PSScriptRoot\uninstall.ps1" -Managed
exit $LASTEXITCODE

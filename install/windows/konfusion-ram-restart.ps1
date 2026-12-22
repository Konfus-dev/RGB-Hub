# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/ram-restart, run by Konfusion's admin helper: restarts the RAM
helper ("RGB-Hub RAM"), which runs with full rights.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\ram-task.ps1"
if (-not (Get-ScheduledTask -TaskName $RamTask -ErrorAction SilentlyContinue)) {
    Write-Host "There is no task '$RamTask': RGB Hub's admin setup has not run."
    exit 1
}
try {
    Restart-RamTask
} catch {
    Write-Host "$_"
    exit 1
}
Write-Host 'The RAM lights helper was restarted.'
exit 0

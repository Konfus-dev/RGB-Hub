# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/ram-restart, run by Konfusion's admin helper: restarts the RAM
helper ("RGB-Hub RAM"), which runs with full rights.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
$task = 'RGB-Hub RAM'
if (-not (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue)) {
    Write-Host "There is no task '$task': RGB Hub's admin setup has not run."
    exit 1
}
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
for ($i = 0; $i -lt 20; $i++) {  # started while it still runs, the start would be ignored
    if ([string](Get-ScheduledTask -TaskName $task).State -ne 'Running') { break }
    Start-Sleep -Milliseconds 500
}
Start-ScheduledTask -TaskName $task
Write-Host 'The RAM lights helper was restarted.'
exit 0

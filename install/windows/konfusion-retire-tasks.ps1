# SPDX-License-Identifier: GPL-3.0-or-later
<#
The admin item rgbhub/retire-tasks, run by Konfusion's admin helper once Konfusion runs
the hub: removes the scheduled tasks that started it at sign-in and updated it, from
when RGB-Hub was installed on its own. The RAM helper's task stays.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
param([string]$UserSid)

$ErrorActionPreference = 'Stop'
$left = @()
foreach ($task in @('RGB-Hub update', 'RGB-Hub')) {
    if (-not (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue)) { continue }
    try {
        Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $task -Confirm:$false
    } catch {
        Write-Host "The task '$task': $_"
    }
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { $left += $task }
    else { Write-Host "Removed the task '$task'" }
}
if ($left.Count) {
    Write-Host ('Could not remove: ' + ($left -join ', '))
    exit 1
}
exit 0

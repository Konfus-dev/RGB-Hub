# SPDX-License-Identifier: GPL-3.0-or-later
<#
Stopping and starting the RAM helper's task "RGB-Hub RAM". Only functions, dot-sourced
by finish-setup.ps1, uninstall.ps1 and konfusion-ram-restart.ps1 beside this file.

The helper is asked to stop and then waited for. It is never ended by force from here:
it may be writing to the RAM.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>

$RamTask = 'RGB-Hub RAM'

function Test-RamTaskRuns {
    return ([string](Get-ScheduledTask -TaskName $RamTask -ErrorAction SilentlyContinue).State -eq 'Running')
}

function Stop-RamTask {
    # Returns once it has stopped (or there is no such task); throws if it has not after 10 seconds.
    Stop-ScheduledTask -TaskName $RamTask -ErrorAction SilentlyContinue
    for ($i = 0; ($i -lt 20) -and (Test-RamTaskRuns); $i++) { Start-Sleep -Milliseconds 500 }
    if (Test-RamTaskRuns) {
        throw ('The RAM lights helper is still running 10 seconds after it was asked to stop. ' +
            'It was left alone, because it may be writing to the RAM. Restart the PC, then try again.')
    }
}

function Restart-RamTask {
    Stop-RamTask  # started while it still runs, the start would be ignored
    Start-ScheduledTask -TaskName $RamTask
}

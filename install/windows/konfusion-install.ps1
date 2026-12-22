# SPDX-License-Identifier: GPL-3.0-or-later
<#
Install this version of RGB Hub for Konfusion, on Windows. Konfusion runs it as the
owner (no admin rights), hidden, from a folder with the files of a commit it checked
the signature of, which is deleted afterwards:

    KONFUSION_COMMIT    the commit
    KONFUSION_PLUGINS   where Konfusion keeps its tools' manifests

- Windows' embeddable Python and pip into %LOCALAPPDATA%\Programs\RGB-Hub, when they
  are not there yet (pinned in pins.json, checksums checked). A Python that works is
  kept: the hub is running from it.
- The key the hub and the RAM helper share, when there is none
  (%LOCALAPPDATA%\rgbhub\ram-key, 32 random bytes).
- The version itself: rgbhub\updater\install.py --managed of these same files, which
  also says what is left for the admin prompt (ADMIN-ITEM lines).

It asks for nothing, starts and stops nothing, and leaves the settings alone. Not 0:
nothing was installed. Settings, pictures and looks stay as they are.

Written for Windows PowerShell 5.1 (part of Windows 11); ASCII only.
#>
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest is very slow with its progress bar
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }  # as Konfusion reads it

. "$PSScriptRoot\install.ps1"  # its functions
$Boot = 'import sys; [s.reconfigure(encoding=''utf-8'', errors=''replace'') for s in (sys.stdout, sys.stderr)]; ' +
    'sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv.pop(1)); ' +
    'from rgbhub.updater.install import main; sys.exit(main(sys.argv[1:]))'

function Test-Python([string]$Folder) {
    # Is there a Python in $Folder that runs?
    foreach ($name in @('python.exe', 'pythonw.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Folder $name))) { return $false }
    }
    $ErrorActionPreference = 'Continue'
    & (Join-Path $Folder 'python.exe') -I -c 'import ssl, zipfile' | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function New-OwnKey([string]$Path) {
    if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path -Force).Length -eq 32)) { return }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    $bytes = New-Object byte[] 32
    $random = New-Object Security.Cryptography.RNGCryptoServiceProvider
    $random.GetBytes($bytes)
    $random.Dispose()
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
    [IO.File]::WriteAllBytes($Path, $bytes)
}

$temp = $null
try {
    $system = Get-CimInstance Win32_ComputerSystem
    if (Test-VirtualMachine "$($system.Manufacturer) $($system.Model)") {
        throw 'this is a virtual machine; the lights belong to the real PC'
    }
    $commit = $env:KONFUSION_COMMIT
    if ($commit -cnotmatch '^[0-9a-f]{40}$') { throw 'KONFUSION_COMMIT names no commit: only Konfusion runs this' }
    $tree = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..").ProviderPath
    $root = Join-Path $env:LOCALAPPDATA 'Programs\RGB-Hub'
    $python = Join-Path $root 'python'
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $pins = Read-Pins "$PSScriptRoot\pins.json"
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('rgbhub-install-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temp | Out-Null

    if (-not (Test-Python $python)) {
        Write-Host 'PROGRESS: 1|Downloading Python'
        $zip = Get-Checked $pins.python $temp "Windows' Python $($pins.python.version)"
        Set-OwnPython $zip $pins $root
    }
    $pip = Join-Path $root 'pip.whl'
    if (-not ((Test-Path -LiteralPath $pip) -and (Test-Checksum $pip $pins.pip.sha256))) {
        Write-Host 'PROGRESS: 3|Downloading pip'
        try {
            $whl = Get-Checked $pins.pip $temp "pip $($pins.pip.version)"
            Copy-Item -Force -LiteralPath $whl -Destination $pip
        } catch {
            # An older one still does; and often no library has to be installed at all.
            if (-not (Test-Path -LiteralPath $pip)) { throw }
            Write-Host "Keeping the older pip: $_"
        }
    }
    New-OwnKey (Join-Path $env:LOCALAPPDATA 'rgbhub\ram-key')

    # Python writes its log to stderr; Windows PowerShell 5.1 must not take that as an error.
    $ErrorActionPreference = 'Continue'
    & (Join-Path $python 'python.exe') -I -c $Boot "$tree\service" --platform windows --managed --tree $tree --sha $commit --root $root
    exit $LASTEXITCODE
} catch {
    Write-Host "RGB Hub was not installed: $_"
    exit 1
} finally {
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

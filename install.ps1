#requires -version 5.1
[CmdletBinding()]
param(
    [switch]$Startup,
    [switch]$Launch,
    [switch]$SkipDoctor
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "== $Text" -ForegroundColor Cyan
}

Write-Step 'MechKeys setup'

$venvPython = Join-Path $Root '.venv\Scripts\python.exe'
$venvUsable = $false
if (Test-Path $venvPython) {
    & $venvPython -c "import sys" 2>$null
    $venvUsable = ($LASTEXITCODE -eq 0)
}
if (-not $venvUsable) {
    if (Test-Path (Join-Path $Root '.venv')) {
        Write-Step 'Removing unusable virtual environment'
        Remove-Item (Join-Path $Root '.venv') -Recurse -Force
    }
    Write-Step 'Creating Python virtual environment'
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($ver in @('3.12', '3.13', '3.11', '3.10', '3')) {
            & py "-$ver" -m venv (Join-Path $Root '.venv') 2>$null
            if ($LASTEXITCODE -eq 0 -and (Test-Path $venvPython)) {
                $created = $true
                break
            }
        }
    }
    if (-not $created) {
        if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
            throw 'Python 3.10+ was not found. Install it from https://www.python.org/downloads/ and run this again.'
        }
        & python -m venv (Join-Path $Root '.venv')
    }
    if (-not (Test-Path $venvPython)) {
        throw 'Could not create the virtual environment.'
    }
}

$versionText = & $venvPython -c "import sys; print(str(sys.version_info.major) + '.' + str(sys.version_info.minor))"
if ([version]$versionText -lt [version]'3.10') {
    Write-Step 'Replacing an unsupported virtual environment'
    Remove-Item (Join-Path $Root '.venv') -Recurse -Force -ErrorAction SilentlyContinue
    throw "Python 3.10 or newer is required (found $versionText). Install it and run install.ps1 again."
}

Write-Step 'Installing dependencies'
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) {
    throw 'Dependency installation failed.'
}

Write-Step 'Creating shortcuts'
$iconOutput = & $venvPython (Join-Path $Root 'main.py') --write-icon
if ($LASTEXITCODE -ne 0) {
    throw 'Could not write the MechKeys icon.'
}
$iconPath = ($iconOutput | Select-Object -Last 1).Trim()
if (-not $iconPath -or -not (Test-Path $iconPath)) {
    throw "The icon command succeeded but did not produce a usable icon path: $iconPath"
}

& $venvPython (Join-Path $Root 'main.py') --install-shortcut
if ($LASTEXITCODE -ne 0) {
    throw 'Could not create the Start Menu shortcut.'
}
$shortcutPath = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\MechKeys.lnk'
if (-not (Test-Path $shortcutPath)) {
    throw "The shortcut command succeeded but $shortcutPath was not created."
}

if ($Startup) {
    & $venvPython (Join-Path $Root 'main.py') --install-startup
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not create the startup shortcut.'
    }
    $startupPath = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\MechKeys.lnk'
    if (-not (Test-Path $startupPath)) {
        throw "The startup command succeeded but $startupPath was not created."
    }
}

if (-not $SkipDoctor) {
    Write-Step 'Checking audio'
    & $venvPython (Join-Path $Root 'main.py') --doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'The audio check failed. See %LOCALAPPDATA%\MechKeys\logs\mechkeys.log.'
    }
}

if ($Launch) {
    Write-Step 'Starting MechKeys'
    Start-Process -FilePath (Join-Path $Root '.venv\Scripts\pythonw.exe') `
        -ArgumentList @("`"$Root\main.py`"") -WorkingDirectory $Root
}

Write-Host ""
Write-Host 'MechKeys is installed.' -ForegroundColor Green
Write-Host '  Start:   double-click start-mechkeys.vbs, or use the MechKeys Start Menu shortcut'
Write-Host '  Mute:    Ctrl+Alt+F9, or click the tray icon'
Write-Host '  Config:  %APPDATA%\MechKeys\config.json'
Write-Host '  Sounds:  the sounds folder next to this script'
if (-not $Startup) {
    Write-Host '  Autostart: tray menu > "Start with Windows", or run install.ps1 -Startup'
}

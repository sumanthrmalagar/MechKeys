#requires -version 5.1
[CmdletBinding()]
param(
    [switch]$RemoveData
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvPython = Join-Path $Root '.venv\Scripts\python.exe'
$startupLink = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\MechKeys.lnk'
$menuLink = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\MechKeys.lnk'
$problems = @()

Write-Host 'Removing MechKeys shortcuts...'
if (Test-Path $venvPython) {
    & $venvPython (Join-Path $Root 'main.py') --uninstall-startup
    if ($LASTEXITCODE -ne 0) {
        $problems += 'The startup shortcut could not be removed.'
    }
    & $venvPython (Join-Path $Root 'main.py') --uninstall-shortcut
    if ($LASTEXITCODE -ne 0) {
        $problems += 'The Start Menu shortcut could not be removed.'
    }
}
else {
    Remove-Item -LiteralPath $startupLink -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $menuLink -Force -ErrorAction SilentlyContinue
}

if (Test-Path $startupLink) { $problems += "Still present: $startupLink" }
if (Test-Path $menuLink) { $problems += "Still present: $menuLink" }

if ($RemoveData) {
    Write-Host 'Removing configuration and logs...'
    $dataDirs = @(
        (Join-Path $env:APPDATA 'MechKeys'),
        (Join-Path $env:LOCALAPPDATA 'MechKeys')
    )
    foreach ($dir in $dataDirs) {
        $item = Get-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $problems += "Refusing to recursively remove a reparse point: $dir"
            continue
        }
        Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
    }
    foreach ($dir in $dataDirs) {
        if (Test-Path $dir) {
            $problems += "User data still remains at $dir (close MechKeys, then retry)."
        }
    }
}

Write-Host ''
if ($problems.Count -gt 0) {
    Write-Warning 'MechKeys was only partially removed:'
    foreach ($problem in $problems) {
        Write-Warning "  $problem"
    }
    Write-Host "The application folder is still here: $Root"
    exit 1
}

Write-Host 'Shortcuts removed.' -ForegroundColor Green
if ($RemoveData) {
    Write-Host 'Configuration, packs and logs were removed.'
}
Write-Host "The application folder is still here: $Root"
Write-Host 'Exit a running copy from the tray menu first, then delete the folder if you no longer want it.'

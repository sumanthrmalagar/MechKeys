#requires -version 5.1
[CmdletBinding()]
param(
    [ValidateSet('onedir', 'onefile')]
    [string]$Mode = 'onedir',
    [switch]$SkipTests,
    [switch]$NoInstaller,
    [switch]$AllowDirty,
    [switch]$Sign
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$script:ImportedSigningCert = $null
Push-Location $Root
try {
    $Python = Join-Path $Root '.venv\Scripts\python.exe'
    if (-not (Test-Path $Python)) {
        # CI and one-off builders may already have the build dependencies in
        # the active Python; prefer that over failing on a missing local venv.
        $systemPython = Get-Command python -ErrorAction SilentlyContinue
        if (-not $systemPython) {
            throw 'Missing Python. Run install.ps1 or install Python 3.10+ first.'
        }
        $Python = $systemPython.Source
        Write-Warning "No local .venv found; using $Python. Install requirements-dev first."
    }

    & $Python -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw 'PyInstaller is not installed. Run: python -m pip install -r requirements-dev.txt'
    }

    if (-not $AllowDirty) {
        $dirty = @(git status --porcelain)
        if ($LASTEXITCODE -ne 0) {
            throw 'git is required for a release build. Use -AllowDirty only for local experiments.'
        }
        if ($dirty.Count -gt 0) {
            $preview = ($dirty | Select-Object -First 10) -join "`n"
            throw "Working tree is not clean; commit or use -AllowDirty.`n$preview"
        }
    }

    $Version = ((Get-Content (Join-Path $Root 'mechkeys\__init__.py')) -match '__version__') -replace '.*"(.+)".*', '$1'
    if (-not $Version) { throw 'Could not read mechkeys/__init__.py version.' }
    $Version4 = "$Version.0"
    Write-Host "== MechKeys $Version ($Mode)" -ForegroundColor Cyan

    $ReleaseManifest = Join-Path $Root 'sounds\RELEASE_PACKS.txt'
    if (-not (Test-Path $ReleaseManifest)) {
        throw 'sounds/RELEASE_PACKS.txt is missing; refusing to build an unlicensed release.'
    }
    $ReleasePacks = @(Get-Content $ReleaseManifest |
        ForEach-Object { $_.Trim() } |
        Where-Object { $_ -and -not $_.StartsWith('#') })
    if ($ReleasePacks.Count -eq 0) {
        throw 'sounds/RELEASE_PACKS.txt does not list any packs.'
    }
    $ExampleConfig = Get-Content (Join-Path $Root 'config.example.json') -Raw | ConvertFrom-Json
    $DefaultPack = [string]$ExampleConfig.sound_pack
    if (-not $DefaultPack -or $ReleasePacks -notcontains $DefaultPack) {
        throw "The default pack '$DefaultPack' is not approved in sounds/RELEASE_PACKS.txt."
    }

    if (-not $SkipTests) {
        Write-Host '== Unit tests' -ForegroundColor Cyan
        & $Python -m unittest discover -s tests
        if ($LASTEXITCODE -ne 0) { throw 'Unit tests failed.' }
    }

    $Icon = Join-Path $Root 'installer\mechkeys.ico'
    if (-not (Test-Path $Icon)) {
        & $Python main.py --write-icon | Out-Null
        $generated = Join-Path $env:APPDATA 'MechKeys\mechkeys.ico'
        Copy-Item $generated $Icon -Force
    }

    $BuildDir = Join-Path $Root 'build'
    New-Item -ItemType Directory -Force $BuildDir | Out-Null
    $VersionFile = Join-Path $BuildDir 'version_info.txt'
    $versionInfo = @"
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($($Version -replace '\.', ', '), 0),
    prodvers=($($Version -replace '\.', ', '), 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [StringStruct('CompanyName', 'MechKeys'),
         StringStruct('FileDescription', 'MechKeys - system-wide mechanical keyboard sounds'),
         StringStruct('FileVersion', '$Version4'),
         StringStruct('InternalName', 'MechKeys'),
         StringStruct('LegalCopyright', 'MechKeys is MIT licensed. Bundled sound packs are third-party; see THIRD_PARTY_NOTICES.md.'),
         StringStruct('OriginalFilename', 'MechKeys.exe'),
         StringStruct('ProductName', 'MechKeys'),
         StringStruct('ProductVersion', '$Version4'),
         StringStruct('Comments', 'Third-party sound packs; see THIRD_PARTY_NOTICES.md and Pack details.')])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@
    Set-Content $VersionFile $versionInfo -Encoding UTF8

    # Stage only the audio packs approved in RELEASE_PACKS.txt. Unverified
    # local imports remain outside Git and outside every release artifact.
    $SoundStage = Join-Path $BuildDir 'release-sounds'
    Remove-Item $SoundStage -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force $SoundStage | Out-Null
    $SoundPackStage = Join-Path $SoundStage 'packs'
    New-Item -ItemType Directory -Force $SoundPackStage | Out-Null
    foreach ($name in @('ATTRIBUTION.md', 'UNVERIFIED_PACKS.md', 'RELEASE_PACKS.txt')) {
        $source = Join-Path $Root "sounds\$name"
        if (Test-Path $source) {
            Copy-Item $source $SoundStage -Force
        }
    }
    Copy-Item (Join-Path $Root 'sounds\packs\THIRD_PARTY_NOTICES.md') $SoundPackStage -Force
    foreach ($packId in $ReleasePacks) {
        $source = Join-Path $Root "sounds\packs\$packId"
        if (-not (Test-Path $source)) {
            throw "Approved sound pack is missing: $packId"
        }
        Copy-Item $source $SoundPackStage -Recurse -Force
    }

    $PyArgs = @(
        '-m', 'PyInstaller',
        '--noconfirm', '--clean', '--windowed',
        '--name', 'MechKeys',
        '--icon', $Icon,
        '--version-file', $VersionFile,
        '--collect-all', 'sounddevice',
        '--collect-all', 'soundfile',
        '--collect-submodules', 'pynput',
        '--hidden-import', 'pystray._win32',
        '--hidden-import', 'mechkeys.windows_input'
    )
    if ($Mode -eq 'onefile') {
        $PyArgs += @('--onefile', '--add-data', "$SoundStage;sounds")
    }
    else {
        $PyArgs += '--onedir'
    }
    $PyArgs += 'main.py'

    Write-Host '== PyInstaller' -ForegroundColor Cyan
    Remove-Item (Join-Path $Root 'dist\MechKeys') -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $Root 'dist\MechKeys.exe') -Force -ErrorAction SilentlyContinue
    & $Python @PyArgs
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

    $Stage = Join-Path $Root 'dist\MechKeys'
    if ($Mode -eq 'onefile') {
        New-Item -ItemType Directory -Force $Stage | Out-Null
        Move-Item (Join-Path $Root 'dist\MechKeys.exe') (Join-Path $Stage 'MechKeys.exe') -Force
    }

    Write-Host '== Staging' -ForegroundColor Cyan
    if ($Mode -eq 'onedir') {
        Copy-Item $SoundStage (Join-Path $Stage 'sounds') -Recurse -Force
    }
    Copy-Item (Join-Path $Root 'config.example.json'), (Join-Path $Root 'README.md'), (Join-Path $Root 'LICENSE'), (Join-Path $Root 'PACK_SCHEMA.md'), (Join-Path $Root 'THIRD_PARTY_NOTICES.md'), (Join-Path $Root 'installer\SOUND_NOTICE.txt') $Stage -Force
    foreach ($document in @('AUDIO_LICENSE_AUDIT.md', 'PRIVACY_AUDIT.md', 'SECURITY.md')) {
        $source = Join-Path $Root $document
        if (Test-Path $source) {
            Copy-Item $source $Stage -Force
        }
    }

    Write-Host '== Artifact smoke test' -ForegroundColor Cyan
    $exe = Join-Path $Stage 'MechKeys.exe'
    if (-not (Test-Path $exe)) { throw "The packaged executable is missing: $exe" }
    if (-not (Test-Path (Join-Path $Stage 'PACK_SCHEMA.md'))) {
        throw 'PACK_SCHEMA.md was not staged.'
    }
    if ($Mode -eq 'onedir') {
        $stagedPacks = @(Get-ChildItem (Join-Path $Stage 'sounds\packs') -Directory |
            Select-Object -ExpandProperty Name)
        $unexpected = @($stagedPacks | Where-Object { $ReleasePacks -notcontains $_ })
        if ($unexpected.Count -gt 0) {
            throw "Release artifact contains unapproved sound packs: $($unexpected -join ', ')"
        }
        if ($stagedPacks -notcontains $DefaultPack) {
            throw "Release artifact is missing the default pack: $DefaultPack"
        }
        if (Test-Path (Join-Path $Stage 'sounds\packs-unverified')) {
            throw 'Release artifact contains the unverified pack quarantine.'
        }
    }
    # Keep the smoke test away from the developer's real config and packs.
    $smokeData = Join-Path $env:TEMP "mechkeys-smoke-$PID"
    $versionOut = Join-Path $env:TEMP "mechkeys-smoke-version-$PID.txt"
    $versionErr = Join-Path $env:TEMP "mechkeys-smoke-version-$PID.err.txt"
    $validateOut = Join-Path $env:TEMP "mechkeys-smoke-validate-$PID.txt"
    $validateErr = Join-Path $env:TEMP "mechkeys-smoke-validate-$PID.err.txt"
    $previousPortable = $env:MECHKEYS_PORTABLE
    $env:MECHKEYS_PORTABLE = $smokeData
    try {
        # Redirecting stdout is required for the windowed exe: without it the
        # console attach/detach path makes the process exit 120 even though the
        # command succeeded.
        $versionProcess = Start-Process -FilePath $exe -ArgumentList '--version' `
            -RedirectStandardOutput $versionOut -RedirectStandardError $versionErr `
            -Wait -PassThru
        if ($versionProcess.ExitCode -ne 0) {
            $detail = (Get-Content $versionErr -Raw -ErrorAction SilentlyContinue)
            throw "The packaged --version command failed ($($versionProcess.ExitCode)). $detail"
        }
        $versionText = (Get-Content $versionOut -Raw -ErrorAction SilentlyContinue)
        if ($versionText -notmatch [regex]::Escape($Version)) {
            throw "The packaged --version output does not mention ${Version}: $versionText"
        }
        Write-Host "Packaged --version: $($versionText.Trim())"

        $validateProcess = Start-Process -FilePath $exe -ArgumentList '--validate' `
            -RedirectStandardOutput $validateOut -RedirectStandardError $validateErr `
            -Wait -PassThru
        if ($validateProcess.ExitCode -ne 0) {
            $detail = (Get-Content $validateErr -Raw -ErrorAction SilentlyContinue)
            throw "The packaged --validate command failed ($($validateProcess.ExitCode)). $detail"
        }
        Write-Host 'Packaged --validate exited 0'
    }
    finally {
        if ($null -eq $previousPortable) {
            Remove-Item Env:MECHKEYS_PORTABLE -ErrorAction SilentlyContinue
        }
        else {
            $env:MECHKEYS_PORTABLE = $previousPortable
        }
        Remove-Item $smokeData -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item $versionOut, $versionErr, $validateOut, $validateErr `
            -Force -ErrorAction SilentlyContinue
    }

    $cmd = "@echo off`r`n`"%~dp0MechKeys.exe`" %*`r`n"
    Set-Content (Join-Path $Stage 'mechkeys.cmd') $cmd -Encoding ascii

    $signtool = $null
    $signtoolPath = $null
    $signArgs = @()
    if ($Sign) {
        # signtool is not always on PATH on hosted Windows runners; fall back
        # to the newest x64 Windows SDK copy when Get-Command cannot find it.
        $signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue
        if ($signtool) {
            $signtoolPath = $signtool.Source
        }
        else {
            $signtoolPath = Get-ChildItem @(
                (Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin\*\x64\signtool.exe'),
                (Join-Path $env:ProgramFiles 'Windows Kits\10\bin\*\x64\signtool.exe')
            ) -ErrorAction SilentlyContinue |
                Sort-Object FullName -Descending |
                Select-Object -First 1 -ExpandProperty FullName
        }
        if (-not $signtoolPath) { throw 'signtool.exe not found on PATH or in the Windows SDK.' }

        # A self-signed certificate is not trusted by the runner, and writing
        # to the Root store blocks in a non-interactive session, so verify the
        # embedded signature and signer thumbprint directly.
        function Assert-SignedByThumbprint {
            param(
                [Parameter(Mandatory = $true)][string]$Path,
                [Parameter(Mandatory = $true)][string]$ExpectedThumbprint
            )
            $signature = Get-AuthenticodeSignature -FilePath $Path
            if ($signature.Status -eq [System.Management.Automation.SignatureStatus]::NotSigned) {
                throw "The file is not Authenticode signed: $Path"
            }
            if ($signature.Status -eq [System.Management.Automation.SignatureStatus]::HashMismatch) {
                throw "The Authenticode signature does not match the file: $Path"
            }
            if (-not $signature.SignerCertificate) {
                throw "The Authenticode signature has no signer certificate: $Path"
            }
            if ($signature.SignerCertificate.Thumbprint -ne $ExpectedThumbprint) {
                throw "The file was signed by $($signature.SignerCertificate.Thumbprint), expected ${ExpectedThumbprint}: $Path"
            }
        }

        # Prefer a thumbprint already installed in the user's certificate
        # store. For a PFX, import it into CurrentUser\My and sign by
        # thumbprint so the PFX password never appears on a process command
        # line (P3-10). The temporary certificate is removed in the outer
        # finally block.
        $thumbprint = ($env:MECHKEYS_SIGN_THUMBPRINT | ForEach-Object { $_.Trim() })
        if (-not $thumbprint) {
            $cert = $env:MECHKEYS_SIGN_CERT
            if (-not $cert -or -not (Test-Path $cert)) {
                throw 'Signing was requested but MECHKEYS_SIGN_CERT/MECHKEYS_SIGN_THUMBPRINT is missing or unreadable.'
            }
            $password = $env:MECHKEYS_SIGN_PASSWORD
            try {
                $importArgs = @{
                    FilePath = (Resolve-Path $cert).Path
                    CertStoreLocation = 'Cert:\CurrentUser\My'
                }
                if ($password) {
                    $importArgs.Password = ConvertTo-SecureString $password -AsPlainText -Force
                }
                $script:ImportedSigningCert = @(
                    Import-PfxCertificate @importArgs
                ) | Select-Object -First 1
                $thumbprint = $script:ImportedSigningCert.Thumbprint
            }
            catch {
                throw "Could not import the signing certificate: $($_.Exception.Message)"
            }
            if (-not $thumbprint) {
                throw 'The signing certificate was imported but has no thumbprint.'
            }
        }
        $signArgs = @(
            'sign', '/fd', 'sha256',
            '/tr', 'http://timestamp.digicert.com', '/td', 'sha256',
            '/sha1', $thumbprint
        )
        & $signtoolPath @signArgs (Join-Path $Stage 'MechKeys.exe')
        if ($LASTEXITCODE -ne 0) { throw 'Code signing failed.' }
        Assert-SignedByThumbprint -Path (Join-Path $Stage 'MechKeys.exe') -ExpectedThumbprint $thumbprint
    }

    $Zip = Join-Path $Root "dist\MechKeys-$Version-$Mode-win64.zip"
    Remove-Item $Zip -Force -ErrorAction SilentlyContinue
    Compress-Archive -Path $Stage -DestinationPath $Zip -Force
    Write-Host "Portable: $Zip" -ForegroundColor Green

    if (-not $NoInstaller) {
        $iscc = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
            'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            'C:\Program Files\Inno Setup 6\ISCC.exe'
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($iscc) {
            Write-Host '== Installer' -ForegroundColor Cyan
            & $iscc "/DMyAppVersion=$Version" (Join-Path $Root 'installer\MechKeys.iss')
            if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed.' }
        }
        else {
            Write-Warning 'Inno Setup 6 (ISCC.exe) not found; installer skipped.'
        }
    }

    if ($Sign -and $signtoolPath) {
        $setup = Join-Path $Root "dist\MechKeys-$Version-Setup.exe"
        if (Test-Path $setup) {
            & $signtoolPath @signArgs $setup
            if ($LASTEXITCODE -ne 0) { throw 'Setup code signing failed.' }
            Assert-SignedByThumbprint -Path $setup -ExpectedThumbprint $thumbprint
        }
    }

    Write-Host '== SHA256' -ForegroundColor Cyan
    $hashLines = @()
    Get-ChildItem (Join-Path $Root 'dist') -Filter "MechKeys-$Version-*" -File |
        Where-Object { $_.Extension -in @('.zip', '.exe', '.deb', '.gz') } |
        ForEach-Object {
            $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash
            $line = "{0}  {1}" -f $hash, $_.Name
            Write-Host $line
            $hashLines += $line
        }
    if ($hashLines.Count -gt 0) {
        $hashFile = Join-Path $Root "dist\SHA256SUMS-$Version.txt"
        Set-Content -Path $hashFile -Value $hashLines -Encoding ascii
        Write-Host "Checksums: $hashFile"
    }
}
finally {
    if ($script:ImportedSigningCert) {
        try {
            $certPath = 'Cert:\CurrentUser\My\' + $script:ImportedSigningCert.Thumbprint
            Remove-Item -LiteralPath $certPath -Force -ErrorAction Stop
        }
        catch {
            Write-Warning "Could not remove the temporary signing certificate: $($_.Exception.Message)"
        }
    }
    Pop-Location
}

; MechKeys installer (per-user, no admin required).
; Build: "C:\Users\<you>\AppData\Local\Programs\Inno Setup 6\ISCC.exe" installer\MechKeys.iss

#define MyAppName "MechKeys"
#ifndef MyAppVersion
  #error MyAppVersion is not defined. build-release.ps1 passes /DMyAppVersion=<mechkeys/__init__.py>; do not compile this file without it.
#endif
#define MyAppExe "MechKeys.exe"

; Compile-time preflight. Never package a stale dist/MechKeys folder directly:
; build-release.ps1 stages only the approved RELEASE_PACKS.txt set and embeds
; the manifest. The retired Personal use pack directories must not reappear.
#if !FileExists("..\dist\MechKeys\sounds\RELEASE_PACKS.txt")
  #error dist/MechKeys is missing its release manifest. Build it with build-release.ps1; do not compile a stale or hand-assembled folder.
#endif
#if !FileExists("..\dist\MechKeys\sounds\packs\cherry-mx-blue\pack.json")
  #error dist/MechKeys is missing the approved default pack. Build it with build-release.ps1.
#endif
#if FileExists("..\dist\MechKeys\sounds\packs\hyperx-alloy-cherry-mx-blue\pack.json")
  #error dist/MechKeys contains the retired Personal use pack hyperx-alloy-cherry-mx-blue. Rebuild with build-release.ps1.
#endif
#if FileExists("..\dist\MechKeys\sounds\packs\iqunix-q66-holy-panda\pack.json")
  #error dist/MechKeys contains the retired Personal use pack iqunix-q66-holy-panda. Rebuild with build-release.ps1.
#endif
#if FileExists("..\dist\MechKeys\sounds\packs\keychron-q3-blue-x\pack.json")
  #error dist/MechKeys contains the retired Personal use pack keychron-q3-blue-x. Rebuild with build-release.ps1.
#endif
#if FileExists("..\dist\MechKeys\sounds\packs\wob-rainy-75-pro\pack.json")
  #error dist/MechKeys contains the retired Personal use pack wob-rainy-75-pro. Rebuild with build-release.ps1.
#endif
#if FileExists("..\dist\MechKeys\sounds\packs\wuque-ikki68-aurora\pack.json")
  #error dist/MechKeys contains the retired Personal use pack wuque-ikki68-aurora. Rebuild with build-release.ps1.
#endif
#if DirExists("..\dist\MechKeys\sounds\packs-unverified")
  #error dist/MechKeys contains the unverified pack quarantine. Rebuild with build-release.ps1.
#endif

[Setup]
AppId={{B0E4C2A7-9C1D-4F2E-8A3B-6D5E7F8091A2}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppName}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} Setup
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
LicenseFile=..\LICENSE
InfoBeforeFile=SOUND_NOTICE.txt
OutputDir=..\dist
OutputBaseFilename=MechKeys-{#MyAppVersion}-Setup
SetupIconFile=mechkeys.ico
UninstallDisplayIcon={app}\{#MyAppExe}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Force-close the tray app and its Raw Input worker during an upgrade. The app
; saves settings as they change, so there are no unsaved documents to lose.
CloseApplications=force
CloseApplicationsFilter=MechKeys.exe
AppMutex=Local\MechKeys_7B0E4C2A_SingleInstance
RestartApplications=no
UsePreviousAppDir=yes
UninstallDisplayName={#MyAppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "startup"; Description: "Start {#MyAppName} when I sign in"; GroupDescription: "Options:"

[Files]
Source: "..\dist\MechKeys\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Do not delete {app}\_internal before the copy: a failed upgrade would leave
; the application without a runtime and without a rollback. Inno overwrites
; the files in place; obsolete PyInstaller DLLs are harmless.
; Remove Personal use packs that older builds installed. They are no longer
; part of the project and must not survive an in-place upgrade.
Type: filesandordirs; Name: "{app}\sounds\packs\hyperx-alloy-cherry-mx-blue"
Type: filesandordirs; Name: "{app}\sounds\packs\iqunix-q66-holy-panda"
Type: filesandordirs; Name: "{app}\sounds\packs\keychron-q3-blue-x"
Type: filesandordirs; Name: "{app}\sounds\packs\wob-rainy-75-pro"
Type: filesandordirs; Name: "{app}\sounds\packs\wuque-ikki68-aurora"
Type: filesandordirs; Name: "{app}\sounds\packs-unverified"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: startup

[UninstallDelete]
; Remove shortcuts the app may have created at runtime. User configuration,
; packs and logs are intentionally preserved.
Type: files; Name: "{userstartup}\{#MyAppName}.lnk"
Type: files; Name: "{userprograms}\{#MyAppName}.lnk"

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

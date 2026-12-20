; Inno Setup script for mixxx-migrator (Windows installer).
;
; Build from the repo root:
;   ISCC.exe /DAppVersion=2.0.0 packaging\setup.iss
; or simply run packaging\build-windows.bat, which runs PyInstaller first.
; Output: packaging\build\Output\mixxx-migrator-setup-<version>.exe

#define MyAppName "mixxx-migrator"
#define MyAppExe "mixxx-migrator.exe"
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{445c04b7-1e65-404e-a392-a5b955b544b4}}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppPublisher=Jakob Steltner
AppPublisherURL=https://github.com/trurli/mixxx-migrator
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
LicenseFile={#SourcePath}..\LICENSE
OutputDir={#SourcePath}build\Output
OutputBaseFilename=mixxx-migrator-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin

[Files]
Source: "{#SourcePath}build\dist\{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; WorkingDir: "{app}"

[Run]
Filename: "{app}\{#MyAppExe}"; Parameters: "--help"; WorkingDir: "{app}"; Description: "Show --help in a console window"; Flags: postinstall skipifsilent nowait

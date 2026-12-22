; ============================================================================
;  Inventor Connector (Autodesk Inventor -> Odoo) - v1.0
;  Inno Setup installer script
; ============================================================================
;
;  Normally you don't run this by hand: exe_build\build_tray_exe.py builds
;  the exe and then compiles this script automatically.
;
;  Build by hand from a terminal:
;     "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" ^
;          "D:\inventor-integration\installer\Inventor_Odoo_Tray.iss"
;
;  Output (name includes the version and the date/time it was compiled):
;     installer\Output\Inventor_Connector_Setup_1.0.0_<timestamp>.exe
; ============================================================================

#define MyAppName       "Inventor Connector"
#define MyAppVersion    "1.0.0"
#define MyAppPublisher  "Aktiv Software"
; This is the exe packaged into the installer. build_tray_exe.py always
; drops a stable-named copy of its latest build at this exact path (in
; addition to a timestamped archive copy).
#define MyAppExeName    "Inventor_Connector.exe"
; Own AppId (NOT the SolidWorks Connector's): the two apps install, upgrade
; and uninstall independently. Keep it unchanged from now on so later
; versions upgrade this one in place.
#define MyAppId         "{{554C7AE5-48C6-42CF-9ECE-15FB1CBC2FD9}"
; Must match SINGLE_INSTANCE_MUTEX in tray_odoo_app\main.py - lets Setup
; see that the app is running before it replaces the exe.
#define MyAppMutex      "AktivInventorConnector"
; Must match RUN_KEY / VALUE_NAME in tray_odoo_app\autostart.py, so the
; installer's "start at login" option and the app's own "Start with
; Windows" switch are the same setting (no double start).
#define RunKey          "Software\Microsoft\Windows\CurrentVersion\Run"
#define RunValueName    "AktivInventorConnector"

#define BuildTimestamp  GetDateTimeString('yyyymmdd_hhnnss', '', '')

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}
VersionInfoDescription={#MyAppName} Setup
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={userappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Per-user install: no admin prompt needed and the app folder is writable
; for the JSON config and log file that the tray app creates at runtime.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=Output
OutputBaseFilename=Inventor_Connector_Setup_{#MyAppVersion}_{#BuildTimestamp}
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; The app runs in the tray all the time: detect it and offer to close it
; before files are replaced (upgrade) or removed (uninstall).
AppMutex={#MyAppMutex}
CloseApplications=yes
RestartApplications=no
; Company (Aktiv) branding: installer .exe icon, and the wizard banner
; images shown on the welcome/finish pages and page header.
SetupIconFile=..\assets\aktiv_icon.ico
WizardImageFile=..\assets\wizard_large.bmp
WizardSmallImageFile=..\assets\wizard_small.bmp
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "startupicon"; Description: "Start {#MyAppName} automatically when I log in (runs in the system tray)"; GroupDescription: "Startup:"

[Files]
; The PyInstaller-built exe from ..\exe_build\dist\
Source: "..\exe_build\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; Start Menu
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autoprograms}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
; Optional desktop icon
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; "Start at login" = the same per-user Run value the app writes for
; tray menu -> Start with Windows (value format matches autostart.py).
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "{#RunValueName}"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: startupicon

[Run]
; Offer to launch the app right after install finishes.
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Remove the files the app wrote next to the exe, so uninstall leaves a
; clean folder behind.
Type: files; Name: "{app}\odoo_tray_config.json"
Type: files; Name: "{app}\field_mapping.json"
Type: files; Name: "{app}\field_mapping_options.json"
Type: files; Name: "{app}\field_mapping_rules.json"
Type: files; Name: "{app}\push_history.json"
Type: files; Name: "{app}\cad_tray.log"
Type: files; Name: "{app}\cad_tray.log.*"
Type: dirifempty; Name: "{app}"
; Preview / splash picture caches (%LOCALAPPDATA%\AktivInventorConnector)
Type: filesandordirs; Name: "{localappdata}\AktivInventorConnector"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  { "Start with Windows" may also have been switched on from the app's
    tray menu (not only by the installer task) - remove it either way. }
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, '{#RunKey}', '{#RunValueName}');
end;

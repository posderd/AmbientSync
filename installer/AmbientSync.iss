; =============================================================================
; AmbientSync — Native Windows Setup & Clean Uninstaller (Inno Setup 6)
; =============================================================================
; Produces: release\AmbientSync_Setup.exe
; - Modern Windows 11 GUI Setup Wizard with branded AS sidebar & progress bar
; - Clean GUI Uninstaller restoring hardware lighting, ASUS services & startup
; - No version displayed in installer window title, filename, taskbar, or tray
; =============================================================================

#define MyAppName "AmbientSync"
#define MyAppVersion "3.5.0"
#define MyAppPublisher "AmbientSync"
#define MyAppURL "https://github.com/posderd/AmbientSync"
#define MyAppExeName "AmbientSync.exe"

[Setup]
AppId={{9B4E2D84-6A31-4C5E-A72B-3F1E84A90C41}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
DisableReadyPage=no
DisableFinishedPage=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
WizardImageStretch=yes
WizardImageFile=wizard_sidebar_100.bmp,wizard_sidebar_200.bmp
WizardSmallImageFile=wizard_header_100.bmp,wizard_header_200.bmp
SetupIconFile=..\assets\ambientsync.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
AppMutex=AmbientSync_Running_Mutex
CloseApplications=yes
RestartApplications=no
OutputDir=..\release
OutputBaseFilename=AmbientSync_Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start {#MyAppName} automatically when Windows starts (minimized to tray)"; GroupDescription: "Startup:"

[Files]
Source: "..\dist\AmbientSync\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\{#MyAppName}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{sys}\schtasks.exe"; Parameters: "/Create /TN ""AmbientSync_AutoStart"" /TR ""\""{app}\{#MyAppExeName}\"" --minimized"" /SC ONLOGON /RL HIGHEST /F"; Flags: runhidden waituntilterminated; Tasks: autostart
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
procedure RunHidden(const Exe, Params: String);
var
  ResultCode: Integer;
begin
  Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CleanupLegacyAndRunning();
begin
  RunHidden(ExpandConstant('{sys}\taskkill.exe'), '/IM AmbientSync.exe /F');
  RunHidden(ExpandConstant('{sys}\schtasks.exe'), '/Delete /TN "TUF_Ambilight_AutoStart" /F');
  RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'TUFAmbilight');
  Sleep(250);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    CleanupLegacyAndRunning();
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExePath: String;
  AppDataDir: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    RunHidden(ExpandConstant('{sys}\taskkill.exe'), '/IM AmbientSync.exe /F');
    Sleep(250);

    ExePath := ExpandConstant('{app}\{#MyAppExeName}');
    if FileExists(ExePath) then
    begin
      RunHidden(ExePath, '--restore-lighting');
      Sleep(150);
    end;

    RunHidden(ExpandConstant('{sys}\sc.exe'), 'start LightingService');
    RunHidden(ExpandConstant('{sys}\sc.exe'), 'start AsusAuraService');
    RunHidden(ExpandConstant('{sys}\sc.exe'), 'start ArmouryCrateService');

    RunHidden(ExpandConstant('{sys}\schtasks.exe'), '/Delete /TN "AmbientSync_AutoStart" /F');
    RunHidden(ExpandConstant('{sys}\schtasks.exe'), '/Delete /TN "TUF_Ambilight_AutoStart" /F');
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'AmbientSync');
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'TUFAmbilight');
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    AppDataDir := ExpandConstant('{localappdata}\AmbientSync');
    if DirExists(AppDataDir) then
    begin
      if not UninstallSilent then
      begin
        if MsgBox(
          'Do you also want to remove your saved AmbientSync settings and logs?',
          mbConfirmation, MB_YESNO
        ) = IDYES then
        begin
          DelTree(AppDataDir, True, True, True);
        end;
      end;
    end;
  end;
end;

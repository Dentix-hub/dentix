; DENTIX Local Edition v1 — Inno Setup Installer Script
; Separates immutable program binaries ({autopf}\DENTIX) from persistent clinic data (C:\ProgramData\DENTIX).
; Upgrades and Uninstall NEVER delete C:\ProgramData\DENTIX or overwrite config\.env.

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\build_staging"
#endif

[Setup]
AppId={{7B6F1B52-9B2B-4E19-8D4B-4E9B0A1F2C01}
AppName=DENTIX Local Edition
AppVersion={#MyAppVersion}
AppPublisher=DENTIX
DefaultDirName={autopf}\DENTIX
DisableDirPage=yes
DefaultGroupName=DENTIX
OutputBaseFilename=DENTIX-Local-Setup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
DisableWelcomePage=yes
DisableReadyPage=yes
DisableProgramGroupPage=yes
SetupIconFile={#StageDir}\dentix.ico
UninstallDisplayIcon={app}\dentix.ico

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#StageDir}\dentix.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\postgres\*"; DestDir: "{app}\postgres"; Check: NeedsPostgresFiles; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\winsw\*"; DestDir: "{app}\winsw"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\services\*"; DestDir: "{app}\services"; Flags: ignoreversion
Source: "{#StageDir}\scripts\*"; DestDir: "{app}\scripts"; Flags: ignoreversion
; On fresh install install directly into {app}\app; on upgrade stage into {app}\app.new for atomic swap!
Source: "{#StageDir}\app\*"; DestDir: "{app}\app"; Check: IsFreshInstall; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\app\*"; DestDir: "{app}\app.new"; Check: not IsFreshInstall; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\DENTIX\Open DENTIX"; Filename: "{app}\scripts\open_dentix.cmd"; IconFilename: "{app}\dentix.ico"; Comment: "Open DENTIX Clinic System"; Flags: runminimized
Name: "{autoprograms}\DENTIX\Restart DENTIX"; Filename: "{app}\scripts\restart_dentix.cmd"; IconFilename: "{app}\dentix.ico"
Name: "{autoprograms}\DENTIX\Reset Owner Password"; Filename: "{app}\scripts\reset_owner_password.cmd"
Name: "{autoprograms}\DENTIX\Export Support Logs"; Filename: "{app}\scripts\export_support_logs.cmd"
Name: "{autodesktop}\DENTIX"; Filename: "{app}\scripts\open_dentix.cmd"; IconFilename: "{app}\dentix.ico"; Comment: "Open DENTIX Clinic System"; Flags: runminimized

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\fresh_install.ps1"" -InstallRoot ""{app}"""; Check: IsFreshInstall; Flags: waituntilterminated
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\upgrade_install.ps1"" -InstallRoot ""{app}"" -StagedNewApp ""{app}\app.new"""; Check: not IsFreshInstall; Flags: waituntilterminated
Filename: "{app}\scripts\open_dentix.cmd"; Description: "Open DENTIX in browser now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\services\DentixApp.exe"; Parameters: "stop"; Flags: runhidden; RunOnceId: "StopDentixApp"
Filename: "{app}\services\DentixApp.exe"; Parameters: "uninstall"; Flags: runhidden; RunOnceId: "UninstallDentixApp"
Filename: "{app}\services\DentixPostgres.exe"; Parameters: "stop"; Flags: runhidden; RunOnceId: "StopDentixPg"
Filename: "{app}\services\DentixPostgres.exe"; Parameters: "uninstall"; Flags: runhidden; RunOnceId: "UninstallDentixPg"

; NOTE: C:\ProgramData\DENTIX (pgdata, uploads, backups, config\.env, config\license.dlic, logs)
; is INTENTIONALLY NEVER listed in [UninstallDelete] so clinic data is preserved on uninstall/reinstall.

[Code]
function IsFreshInstall: Boolean;
begin
  Result := not FileExists('C:\ProgramData\DENTIX\config\.env');
end;

function NeedsPostgresFiles: Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\postgres\bin\postgres.exe'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  AppSvcExe: String;
  ResultCode: Integer;
begin
  Result := '';
  if not IsFreshInstall() then
  begin
    AppSvcExe := ExpandConstant('{app}\services\DentixApp.exe');
    if FileExists(AppSvcExe) then
    begin
      Exec(AppSvcExe, 'stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      Sleep(1500);
    end;
  end;
end;

function VerifyOptionalSha256Sidecar(): Boolean;
var
  ExePath, SidecarPath, ExpectedHash, ActualHash: String;
  RawText: AnsiString;
begin
  Result := True;
  ExePath := ExpandConstant('{srcexe}');
  SidecarPath := ExePath + '.sha256';
  if FileExists(SidecarPath) then
  begin
    if LoadStringFromFile(SidecarPath, RawText) then
    begin
      ExpectedHash := Lowercase(Trim(Copy(String(RawText), 1, 64)));
      ActualHash := Lowercase(GetSHA256OfFile(ExePath));
      if (Length(ExpectedHash) = 64) and (ActualHash <> ExpectedHash) then
      begin
        MsgBox('ملف التثبيت تالف أو غير مكتمل (SHA-256 mismatch). يرجى إعادة تنزيله من المصدر قبل التثبيت.', mbCriticalError, MB_OK);
        Result := False;
      end;
    end;
  end;
end;

function InitializeSetup(): Boolean;
begin
  Result := VerifyOptionalSha256Sidecar();
  if not Result then
    Exit;
  if not IsFreshInstall() then
  begin
    MsgBox('Detected existing DENTIX installation. Upgrading code in Program Files while keeping all clinic data and keys in C:\ProgramData\DENTIX intact.', mbInformation, MB_OK);
  end;
end;

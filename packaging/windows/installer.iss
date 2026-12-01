#define AppName "PrismWall"
#define AppPublisher "PrismWall"
#ifndef AppVersion
  #define AppVersion "1.1.1"
#endif
#define AppExeName "PrismWall.exe"

[Setup]
AppId={{B1A3B91D-28E2-4CE0-BF73-2F2C6D2B1E9C}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
SetupIconFile=..\..\assets\prismwall.ico
DefaultDirName={localappdata}\Programs\PrismWall
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\prismwall.ico
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
OutputDir=..\..\dist\installer
OutputBaseFilename=windows-wallpaper-{#AppVersion}-win-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=no
RestartApplications=no

[Files]
Source: "..\..\dist\PrismWall\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\assets\prismwall.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\prismwall.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\prismwall.ico"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  ExistingExe: String;
  OldExe: String;
begin
  Result := '';
  NeedsRestart := False;
  ExistingExe := ExpandConstant('{app}\{#AppExeName}');
  if FileExists(ExistingExe) then begin
    Exec(ExistingExe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(300);
  end;
  OldExe := ExpandConstant('{localappdata}\Programs\WindowsWallpaper\WindowsWallpaper.exe');
  if FileExists(OldExe) then begin
    Exec(OldExe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(300);
  end;
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM {#AppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM WindowsWallpaper.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(400);
  DeleteFile(ExpandConstant('{autodesktop}\Windows Wallpaper.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\PrismWall (2).lnk'));
  DeleteFile(ExpandConstant('{autoprograms}\Windows Wallpaper.lnk'));
end;

; Inno Setup script: DFR Culvert Design installer (per-user, no admin rights needed).
; Build:  iscc /DAppVersion=1.0.0 installer\dfr_culvert.iss   (after build_windows.ps1)
#ifndef AppVersion
  #define AppVersion "0.0.0-dev"
#endif
#define AppName "DFR Culvert Design"
#define SrcDir "..\build\DFR Culvert Design"

[Setup]
AppId={{6B3D3C1E-5E7A-4C3B-9F2E-0D6A1F4C8E21}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Department of Feeder Roads (culvert design tool)
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=DFR-Culvert-Design-Setup-{#AppVersion}
SetupIconFile=..\app\assets\dfr_culvert.ico
UninstallDisplayIcon={app}\app\assets\dfr_culvert.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Tasks]
Name: "desktopicon"; Description: "Create a desktop icon"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\dfr_culvert.ico"; Comment: "Culvert design for feeder roads"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\assets\dfr_culvert.ico"; Tasks: desktopicon

[Run]
; Prepare the app during installation (otherwise the first start is very slow): compile the
; Python files and let the catchment engine (pysheds/numba) build its cache.
Filename: "{app}\python\python.exe"; Parameters: "-m compileall -q -j 0 ""{app}\culvert"" ""{app}\app"" ""{app}\python\Lib\site-packages"""; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; StatusMsg: "Preparing the app for first use (1-3 minutes)..."
Filename: "{app}\python\python.exe"; Parameters: "-c ""import pysheds.grid, culvert.catchment, culvert.landcover, geopandas"""; WorkingDir: "{app}"; Flags: runhidden waituntilterminated; StatusMsg: "Preparing the catchment engine..."
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\launcher.py"""; WorkingDir: "{app}"; Description: "Start {#AppName} now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data\dem\cache"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\culvert\__pycache__"
Type: filesandordirs; Name: "{app}\app\__pycache__"
Type: filesandordirs; Name: "{app}\app\components\__pycache__"

[Code]
{ Stop any running copy of the app (python / pythonw started from the install folder),
  so no old server keeps running on replaced files. }
procedure StopRunningApp();
var
  ResultCode: Integer;
  Cmd: String;
begin
  Cmd := '-NoProfile -ExecutionPolicy Bypass -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | ' +
         'Where-Object { $_.Path -like ''' + ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Cmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1500);
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningApp();
  Result := True;
end;

{ Before upgrading, keep a copy of the data folder (users may have entered DFR / GMet values). }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  Dest: String;
begin
  Result := '';
  if DirExists(ExpandConstant('{app}')) then
    StopRunningApp();
  if DirExists(ExpandConstant('{app}\data')) then
  begin
    Dest := ExpandConstant('{app}\data-backup-') + GetDateTimeString('yyyymmdd-hhnnss', #0, #0);
    Exec(ExpandConstant('{cmd}'), '/C xcopy "' + ExpandConstant('{app}\data') + '" "' + Dest +
         '\" /E /I /Q /Y /EXCLUDE:' + ExpandConstant('{tmp}\x.txt'), '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;

procedure InitializeWizard;
begin
  SaveStringToFile(ExpandConstant('{tmp}\x.txt'), '\dem\cache\' + #13#10, False);
end;

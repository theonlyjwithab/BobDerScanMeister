; Inno-Setup-Skript für BobDerScanmeister (ab Inno Setup 6.5.2: Setup.exe bis knapp 4 GB).
; Nicht direkt kompilieren: tools\build_installer.py baut erst build\app und ruft dann ISCC auf.
;
; Installiert ohne Administratorrechte nach %LOCALAPPDATA%\Programs\BobDerScanmeister.
; Die Benutzerdaten (Einstellungen, Regeln, Datenbank) liegen getrennt in
; %LOCALAPPDATA%\BobDerScanmeister und bleiben bei Deinstallation und Update erhalten.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "BobDerScanmeister"
#define AppDir "..\build\app"

[Setup]
AppId={{6F2C3E8A-4B1D-4E7A-9C55-2D8B1A7F0E43}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={localappdata}\Programs\{#AppName}
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename={#AppName}-Setup-{#AppVersion}
SetupIconFile={#AppDir}\bob.ico
UninstallDisplayIcon={app}\bob.ico
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=no
LZMAUseSeparateProcess=yes
CloseApplications=force
RestartApplications=no
ShowLanguageDialog=no

[Languages]
Name: "de"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "Verknüpfung auf dem Desktop anlegen"
Name: "autostart"; Description: "Beim Anmelden automatisch im Hintergrund starten (Scans werden sofort eingelesen)"; Flags: unchecked

[InstallDelete]
; Bei Updates alten Programmcode entfernen, damit keine veralteten Dateien übrig bleiben
Type: filesandordirs; Name: "{app}\bob"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\vendor\llama"
; Reste eingespielter Update-Dateien (alte, bereitgelegte oder verworfene Fassung)
Type: filesandordirs; Name: "{app}\bob.old"
Type: filesandordirs; Name: "{app}\bob.new"
Type: filesandordirs; Name: "{app}\bob.failed"

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Excludes: "\vendor\models\*"; Flags: recursesubdirs ignoreversion createallsubdirs
; Das KI-Modell lässt sich nicht weiter packen: unkomprimiert spart viel Bau- und Installationszeit
Source: "{#AppDir}\vendor\models\*"; DestDir: "{app}\vendor\models"; Flags: nocompression ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m bob --tray"; WorkingDir: "{app}"; IconFilename: "{app}\bob.ico"; Comment: "Scans aufteilen, benennen und einsortieren"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m bob --tray"; WorkingDir: "{app}"; IconFilename: "{app}\bob.ico"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m bob --tray --no-browser"; WorkingDir: "{app}"; IconFilename: "{app}\bob.ico"; Tasks: autostart

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-m bob --tray"; WorkingDir: "{app}"; Description: "{#AppName} jetzt starten"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Zur Laufzeit erzeugte Dateien im Programmordner (z. B. __pycache__); Benutzerdaten liegen woanders
Type: filesandordirs; Name: "{app}"

[Code]
// Laufendes Bob (und die lokale KI) beenden und warten, bis es wirklich weg ist, sonst bleiben
// geöffnete Dateien liegen. Nur Programme aus dem eigenen Programmordner.
procedure StopBob();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -Command "Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith(''' +
    ExpandConstant('{app}') + '\'', ''OrdinalIgnoreCase'') } | ForEach-Object { try { $_.Kill(); [void]$_.WaitForExit(15000) } catch {} }"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopBob();  // bei Updates
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopBob();
end;

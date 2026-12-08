; Machining Planner – Windows installer (Inno Setup 6)
; Built by .github/workflows/windows-app.yml from build\app (embedded Python + deps + app + poppler)

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6D3C2B7E-3F0A-4C5B-9C61-6A1E8F0B2D44}
AppName=Machining Planner
AppVersion={#AppVersion}
AppPublisher=Suman Chandra
DefaultDirName={localappdata}\Programs\Machining Planner
DefaultGroupName=Machining Planner
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=..\..\dist
OutputBaseFilename=MachiningPlanner-Setup-{#AppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\app.ico
Compression=lzma2/fast
SolidCompression=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\..\build\app\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "app.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Machining Planner"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m mplanner.desktop"; WorkingDir: "{app}\src"; IconFilename: "{app}\app.ico"
Name: "{group}\Uninstall Machining Planner"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Machining Planner"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m mplanner.desktop"; WorkingDir: "{app}\src"; IconFilename: "{app}\app.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-m mplanner.desktop"; WorkingDir: "{app}\src"; Description: "Start Machining Planner"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python\Lib\site-packages\**\__pycache__"

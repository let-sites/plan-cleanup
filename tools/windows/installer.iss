; Plan Cleanup Setup.exe (Inno Setup). Built by .github/workflows/build.yml on GitHub's Windows machine.
; Installs for the current user only (no admin password), so the app can update itself from the team folder.
#define AppVersion GetEnv('PC_VERSION')
[Setup]
AppId={{8B3B6F1E-4C61-4C3E-9C1E-5A3C0E1D7B42}
AppName=Plan Cleanup
AppVersion={#AppVersion}
AppPublisher=LET Design Works
DefaultDirName={localappdata}\Programs\Plan Cleanup
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=PlanCleanup-Setup
SetupIconFile=..\..\assets\icon.ico
UninstallDisplayIcon={app}\app\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
; An open Plan Cleanup holds its files: close it before replacing them (no 'Access is denied' halfway)
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no

[Files]
Source: "..\..\dist\PlanCleanup\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userdesktop}\Plan Cleanup"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run_plancleanup.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\icon.ico"
Name: "{userprograms}\Plan Cleanup"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run_plancleanup.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\icon.ico"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\run_plancleanup.py"""; WorkingDir: "{app}\app"; Description: "Open Plan Cleanup"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

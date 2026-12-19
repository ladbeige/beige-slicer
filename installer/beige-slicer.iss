; Beige Slicer installer (Inno Setup 6). Built by installer/build.py, which
; fills the "stage" folder first; don't compile this by hand.
;
; Per-user install: no admin prompt, nothing outside the user's own folders.
; Never touches other slicers (OrcaSlicer etc.): Beige brings its own engine.
; Settings live in %LOCALAPPDATA%\BeigeSlicer and survive updates and uninstall.

#ifndef AppVersion
  #define AppVersion "0.0"
#endif

[Setup]
AppId={{6C1B5E4A-3F2D-4B8E-9A71-BE16E5C11CE0}
AppName=Beige Slicer
AppVersion={#AppVersion}
AppVerName=Beige Slicer {#AppVersion}
AppPublisher=ladbeige
AppPublisherURL=https://github.com/ladbeige/beige-slicer
AppSupportURL=https://github.com/ladbeige/beige-slicer/issues
DefaultDirName={localappdata}\Programs\Beige Slicer
DefaultGroupName=Beige Slicer
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=BeigeSlicer-{#AppVersion}-setup
SetupIconFile=stage\app\beige.ico
UninstallDisplayIcon={app}\app\beige.ico
UninstallDisplayName=Beige Slicer
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Put a Beige Slicer shortcut on the desktop"; Flags: unchecked

[Files]
Source: "stage\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; An update replaces the app files cleanly (old engine files can't linger).
Type: filesandordirs; Name: "{app}\engine"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\orca"
Type: filesandordirs; Name: "{app}\orca-profiles"
Type: filesandordirs; Name: "{app}\go2rtc"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\__pycache__"
Type: filesandordirs; Name: "{app}\engine\__pycache__"

[Registry]
; Remove the optional "Start with Windows" entry if Beige made one.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "BeigeSlicer"; ValueType: none; Flags: uninsdeletevalue dontcreatekey

[Icons]
Name: "{userprograms}\Beige Slicer"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\server.py"" --app"; WorkingDir: "{app}"; IconFilename: "{app}\app\beige.ico"; Comment: "Slice and print on your 3D printers"
Name: "{userdesktop}\Beige Slicer"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\server.py"" --app"; WorkingDir: "{app}"; IconFilename: "{app}\app\beige.ico"; Comment: "Slice and print on your 3D printers"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\server.py"" --app"; WorkingDir: "{app}"; Description: "Open Beige Slicer now"; Flags: postinstall nowait skipifsilent

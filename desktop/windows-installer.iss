[Setup]
SetupIconFile=icons\locket.ico
AppId=LocketRecorder
AppName=Locket Recorder
AppVersion={#AppVersion}
AppPublisher=Locket contributors
AppPublisherURL=https://github.com/gyf2026/locket-memory
DefaultDirName={localappdata}\Programs\Locket Recorder
DefaultGroupName=Locket Recorder
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=Locket Recorder
UninstallDisplayIcon={app}\Locket Recorder.exe
OutputBaseFilename=recorder-locket-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinese"; MessagesFile: "{#ChineseMessages}"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "icons\locket.ico"; DestDir: "{app}\resources"; DestName: "locket-taskbar-v2.ico"; Flags: ignoreversion
Source: "{#AppSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Locket Recorder"; Filename: "{app}\Locket Recorder.exe"; WorkingDir: "{app}"; IconFilename: "{app}\resources\locket-taskbar-v2.ico"; AppUserModelID: "com.locket.recorder"
Name: "{autodesktop}\Locket Recorder"; Filename: "{app}\Locket Recorder.exe"; WorkingDir: "{app}"; IconFilename: "{app}\resources\locket-taskbar-v2.ico"; AppUserModelID: "com.locket.recorder"; Tasks: desktopicon

[Run]
Filename: "{app}\Locket Recorder.exe"; Description: "{cm:LaunchProgram,Locket Recorder}"; Flags: nowait postinstall skipifsilent

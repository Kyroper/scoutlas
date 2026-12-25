; Inno Setup script for the per-user Scoutlas installer. build-onedir.ps1 passes SourceDir, OutputDir and AppVersion.
; Files unpacked by an installer do not carry Windows' "downloaded from the internet" mark, unlike files from a zip.
#ifndef AppVersion
  #error Run packaging\windows\build-onedir.ps1 instead of compiling this file directly.
#endif

[Setup]
AppId={{B7C0E1C4-5E0B-4E0C-9C5B-6E3B0D1F52A7}
AppName=Scoutlas
AppVersion={#AppVersion}
AppVerName=Scoutlas {#AppVersion}
AppPublisher=Scoutlas
AppPublisherURL=https://github.com/Kyroper/scoutlas
AppSupportURL=https://github.com/Kyroper/scoutlas/issues
VersionInfoVersion={#AppVersion}
VersionInfoDescription=Scoutlas Setup
DefaultDirName={localappdata}\Programs\Scoutlas
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
DisableProgramGroupPage=yes
DisableReadyPage=yes
ShowLanguageDialog=auto
AppMutex=Scoutlas_SingleInstance_Mutex
CloseApplications=yes
RestartApplications=no
WizardStyle=modern
SetupIconFile=scoutlas.ico
UninstallDisplayIcon={app}\Scoutlas.exe
OutputDir={#OutputDir}
OutputBaseFilename=Scoutlas-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "it"; MessagesFile: "compiler:Languages\Italian.isl"

[CustomMessages]
en.DeleteData=Do you also want to delete your Scoutlas data: careers, snapshots and transfer board?%n%nYour EA SPORTS FC saves are not touched. This cannot be undone.%n%n%1
tr.DeleteData=Scoutlas verilerini de silmek istiyor musun: kariyerler, kayıtlar ve transfer tahtası?%n%nEA SPORTS FC save'lerine dokunulmaz. Bu işlem geri alınamaz.%n%n%1
es.DeleteData=¿Quieres eliminar también tus datos de Scoutlas: carreras, capturas y tablero de fichajes?%n%nTus partidas de EA SPORTS FC no se tocan. Esta acción no se puede deshacer.%n%n%1
it.DeleteData=Vuoi eliminare anche i tuoi dati di Scoutlas: carriere, istantanee e lavagna trasferimenti?%n%nI tuoi salvataggi di EA SPORTS FC non vengono toccati. L'operazione non può essere annullata.%n%n%1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; An update replaces the whole program, so files that a new version no longer has do not stay behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Scoutlas"; Filename: "{app}\Scoutlas.exe"
Name: "{autodesktop}\Scoutlas"; Filename: "{app}\Scoutlas.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Scoutlas.exe"; Description: "{cm:LaunchProgram,Scoutlas}"; Flags: nowait postinstall skipifsilent

[Code]
// The data stays unless the user says otherwise; a silent uninstall always keeps it.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if CurUninstallStep <> usPostUninstall then Exit;
  Data := ExpandConstant('{localappdata}\Scoutlas');
  if FileExists(Data + '\db\history.sqlite') then
    if SuppressibleMsgBox(FmtMessage(CustomMessage('DeleteData'), [Data]), mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(Data, True, True, True);
end;

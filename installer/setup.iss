; The installer. Compiled by build.py, which passes in AppName (also the name of the
; .exe), AppVersion, Source (the finished app folder) and Icon.

[Setup]
; Never change the AppId: it is how a new version finds the old one to replace.
AppId={{6B0B8E0B-5B0A-4B57-9A3C-3C5B7F2D1E64}
AppName={#AppName}
AppPublisher=The {#AppName} Authors
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
; For this user only, so that no administrator is needed.
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
; NextButtonClick asks instead, and not about a folder that was left by an uninstall.
DirExistsWarning=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 22H2, the oldest it is tested on.
MinVersion=10.0.19045
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\{#AppName}.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Asks to close the app first, also to uninstall: a run still going would keep old
; files in place. The app holds this, see programs.py.
AppMutex=Slidelogue-running
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Libraries of an older version that the new one no longer has. Only these: beside
; _internal are the user's downloads, in models, gpu and programs (see
; default_data_directory in settings.py), which an update must leave alone.
Type: filesandordirs; Name: "{app}\_internal"

[Dirs]
; Taken away by an uninstall once it is empty, also if it was there before: with the
; downloads of an earlier installation in it, say.
Name: "{app}"; Flags: uninsalwaysuninstall

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Code]
{ Asks before installing into a folder that is there already, unless it holds the
  app's own downloads, which an uninstall leaves there unless told otherwise. }
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Folder: String;
begin
  Result := True;
  Folder := WizardDirValue;
  if (CurPageID = wpSelectDir) and DirExists(Folder)
      and not FileExists(AddBackslash(Folder) + '.slidelogue') then
    Result := SuppressibleMsgBox(FmtMessage(SetupMessage(msgDirExists), [Folder]),
      mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;

{ Downloads and settings stay unless the user says otherwise: the models are
  gigabytes, and they may only be reinstalling. The app does the deleting itself
  (removal.py), while it is still there: it knows where the user put them. }
function DeleteData(var Problem: String): Boolean;
var
  Left: String;
  Report: String;
  Lines: TArrayOfString;
  Code, I: Integer;
begin
  Report := ExpandConstant('{tmp}\left.txt');
  DeleteFile(Report);
  Result := Exec(ExpandConstant('{app}\{#AppName}.exe'), '--delete-data "' + Report + '"', '',
    SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  Left := '';
  if LoadStringsFromFile(Report, Lines) then
    for I := 0 to GetArrayLength(Lines) - 1 do
      Left := Left + #13#10 + Lines[I];
  if Left <> '' then
    Problem := 'Some of it could not be deleted.' + #13#10 + Left + #13#10#13#10
      + 'A file may be in use, or the disk not connected. Put that right and choose Retry, '
      + 'or choose Cancel to leave it there.'
  else
    { The app did not get as far as saying: its files may be damaged, or blocked. }
    Problem := '{#AppName} could not be run to delete it. Choose Retry, or choose Cancel '
      + 'and delete what is left yourself. It is in:' + #13#10#13#10
      + ExpandConstant('{app}') + #13#10
      + ExpandConstant('{localappdata}\{#AppName}') + #13#10
      + ExpandConstant('{userappdata}\{#AppName}') + #13#10#13#10
      + 'If you chose another folder for downloads, some is there too. '
      + 'The file downloads.json in the last folder says where.';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Problem: String;
begin
  if (CurUninstallStep <> usUninstall) or UninstallSilent then
    Exit;
  if MsgBox('Also delete the downloaded speech models (several GB), saved sign-in cookies, logs and settings?'
      + #13#10#13#10 + 'Your videos, transcripts and notes are not touched either way.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) <> IDYES then
    Exit;
  while not DeleteData(Problem) do
    if MsgBox(Problem, mbError, MB_RETRYCANCEL) <> IDRETRY then
      Exit;
end;

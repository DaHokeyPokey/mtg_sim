; Inno Setup script for the Windows installer. After the PyInstaller build (mtg_sim.spec), run it from the repo root
; with the version from pyproject.toml:
;   iscc /DAppVersion=X.Y.Z packaging\mtg_sim.iss
; It makes dist\mtg-sim-X.Y.Z-setup.exe from dist\mtg_sim, with the icon that the PyInstaller build draws in
; dist\mtg_sim.ico from desktop\mtg-sim.png. Setup installs the app for the current user only, with no admin prompt,
; and adds a Start menu entry and a desktop shortcut, which the user can untick. Setup and its uninstaller never touch
; the user's settings (in the registry under HKCU\Software\mtg_sim), matchup folders, run/ folders or Forge: the
; uninstaller removes only what setup installed.
#ifndef AppVersion
#error Pass the version from pyproject.toml: iscc /DAppVersion=X.Y.Z packaging\mtg_sim.iss
#endif

[Setup]
; The same AppId in every version, never changed: it is how a newer setup finds the installed app and upgrades it in place.
AppId={{683C6BA2-B52E-41DA-A740-0482848989B4}
AppName=Sealed deck sim
AppVersion={#AppVersion}
PrivilegesRequired=lowest
; For the current user, {autopf} is their own Programs folder (%LOCALAPPDATA%\Programs).
DefaultDirName={autopf}\Sealed deck sim
DisableProgramGroupPage=yes
; Before replacing the files, close the app if it's running (through the Restart Manager).
CloseApplications=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=mtg-sim-{#AppVersion}-setup
SetupIconFile=..\dist\mtg_sim.ico
; The app's icon in Settings > Apps.
UninstallDisplayIcon={app}\mtg_sim.exe

[Tasks]
; Ticked by default. For the current user, {autodesktop} is their own desktop.
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\mtg_sim\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Sealed deck sim"; Filename: "{app}\mtg_sim.exe"
Name: "{autodesktop}\Sealed deck sim"; Filename: "{app}\mtg_sim.exe"; Tasks: desktopicon

[Code]
// An older setup never replaces a newer version. If the app is registered but its version can't be read, setup can't
// tell, so every setup stops. Either way it says why and ends with code 1, also when silent.
function InitializeSetup(): Boolean;
var
  Key, Installed: String;
  InstalledVersion, ThisVersion: Int64;
begin
  Result := True;
  Key := ExpandConstant('Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1');
  if not RegKeyExists(HKCU, Key) then
    Exit;
  StrToVersion('{#AppVersion}', ThisVersion);
  // Trim: an empty version must not read as 0.0.0.0.
  if not (RegQueryStringValue(HKCU, Key, 'DisplayVersion', Installed) and (Trim(Installed) <> '')
    and StrToVersion(Installed, InstalledVersion)) then
  begin
    SuppressibleMsgBox('Sealed deck sim is installed, but setup cannot read its version. Uninstall it first, in '
      + 'Settings > Apps > Installed apps, then run this setup again.', mbError, MB_OK, IDOK);
    Result := False;
  end
  else if ComparePackedVersion(InstalledVersion, ThisVersion) > 0 then
  begin
    SuppressibleMsgBox('Sealed deck sim ' + Installed + ' is installed, which is newer than this setup ({#AppVersion}). '
      + 'Setup will not replace it.', mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

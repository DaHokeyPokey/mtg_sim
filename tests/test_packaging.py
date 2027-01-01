"""The Windows installer (#83) and the Ubuntu package (#84): their checked-in files, the app's icon (#98), the workflows
that build and release them, and the README.

These read the checked-in files. build.yml's run on a pull request is what builds, installs and starts them."""
import contextlib
import io
import re
import runpy
import struct
import textwrap
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "{{683C6BA2-B52E-41DA-A740-0482848989B4}"  # never change it: a newer setup finds the installed app by it
PIN = r"@[0-9a-f]{40} # v\d+\.\d+\.\d+"  # a commit with its version: any, so a Dependabot bump still passes
PINNED = re.compile(rf"uses: [\w.-]+/[\w.-]+{PIN}$", re.M)


def assert_actions_pinned(test, workflow):
    """Every action from another repository is pinned to a commit, with its version alongside."""
    test.assertEqual(len(PINNED.findall(workflow)), len(re.findall(r"uses: (?!\./)", workflow)))


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def section(script, name):
    """The lines of an Inno Setup section without its comments, or None when the script has no such section."""
    match = re.search(rf"^\[{name}\]\n(.*?)(?=^\[\w+\]$|\Z)", script, re.M | re.S)
    return match and [line for line in match[1].splitlines() if line.strip() and not line.startswith(";")]


def jobs(workflow):
    """Each job's text, by its id."""
    return dict(re.findall(r"^  ([\w-]+):(?: #[^\n]*)?\n(.*?)(?=^  [\w-]+:(?: #[^\n]*)?\n|\Z)",
                           workflow.split("\njobs:\n", 1)[1], re.M | re.S))


def heading(markdown, title):
    return re.search(rf"^#+ {title}\n(.*?)(?=^##|\Z)", markdown, re.M | re.S)[1]


class InstallerScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = read("packaging/mtg_sim.iss")
        cls.setup = section(cls.script, "Setup")

    def test_one_app_id_in_every_version(self):
        self.assertEqual([line for line in self.setup if line.startswith("AppId=")], [f"AppId={APP_ID}"])

    def test_it_installs_for_the_user_without_an_admin_prompt(self):
        self.assertIn("PrivilegesRequired=lowest", self.setup)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed", self.script)
        self.assertIn(r"DefaultDirName={autopf}\Sealed deck sim", self.setup)

    def test_the_version_and_the_file_name_come_from_the_command_line(self):
        self.assertRegex(self.script, r"#ifndef AppVersion\n *#error .*/DAppVersion=")
        self.assertIn("AppVersion={#AppVersion}", self.setup)
        self.assertIn("OutputBaseFilename=mtg-sim-{#AppVersion}-setup", self.setup)
        self.assertIn(r"OutputDir=..\dist", self.setup)

    def test_it_installs_the_pyinstaller_folder_and_nothing_else(self):
        self.assertEqual(section(self.script, "Files"),
                         [r'Source: "..\dist\mtg_sim\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs'])

    def test_a_start_menu_entry_named_like_the_window_and_a_desktop_shortcut_ticked_by_default(self):
        self.assertIn('self.setWindowTitle("Sealed deck sim")', read("desktop/window.py"))
        self.assertIn("AppName=Sealed deck sim", self.setup)
        self.assertEqual(section(self.script, "Icons"),
                         [r'Name: "{autoprograms}\Sealed deck sim"; Filename: "{app}\mtg_sim.exe"',
                          r'Name: "{autodesktop}\Sealed deck sim"; Filename: "{app}\mtg_sim.exe"; Tasks: desktopicon'])
        # no unchecked or checkedonce flag, so it's ticked; the uninstaller removes the shortcut with the app
        self.assertEqual(section(self.script, "Tasks"), ['Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; '
                                                         'GroupDescription: "{cm:AdditionalIcons}"'])

    def test_it_closes_the_running_app_before_replacing_its_files(self):
        self.assertIn("CloseApplications=yes", self.setup)

    def test_setup_and_the_installed_app_show_the_apps_icon(self):
        self.assertIn(r"SetupIconFile=..\dist\mtg_sim.ico", self.setup)
        self.assertIn('Path(DISTPATH) / "mtg_sim.ico"', read("packaging/mtg_sim.spec"))  # the build draws it there, dist/
        self.assertIn(r"UninstallDisplayIcon={app}\mtg_sim.exe", self.setup)  # in Settings > Apps

    def test_setup_and_its_uninstaller_leave_the_users_settings_and_data_alone(self):
        # The uninstaller removes only the files setup installed; settings are in HKCU\Software\mtg_sim.
        for name in "Registry", "Dirs", "InstallDelete", "UninstallDelete", "UninstallRun":
            self.assertIsNone(section(self.script, name), name)
        self.assertNotIn("uninsdelete", self.script.lower())

    def test_an_older_setup_refuses_to_replace_a_newer_version(self):
        code = "\n".join(section(self.script, "Code"))
        self.assertIn("function InitializeSetup(): Boolean;", code)
        self.assertIn(r"""Key := ExpandConstant('Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1');""", code)
        self.assertIn("StrToVersion('{#AppVersion}', ThisVersion)", code)
        self.assertIn("else if ComparePackedVersion(InstalledVersion, ThisVersion) > 0 then", code)
        self.assertIn("SuppressibleMsgBox(", code)  # /SUPPRESSMSGBOXES answers it, so a silent run ends with code 1
        self.assertEqual(code.count("Result := False;"), 2)

    def test_every_setup_refuses_when_the_app_is_registered_but_its_version_cannot_be_read(self):
        code = "\n".join(section(self.script, "Code"))
        no_key = code.find("if not RegKeyExists(HKCU, Key) then\n    Exit;")  # nothing registered: a fresh install
        unreadable = code.find("if not (RegQueryStringValue(HKCU, Key, 'DisplayVersion', Installed) and (Trim(Installed) <> '')\n"
                               "    and StrToVersion(Installed, InstalledVersion)) then")
        message = code.find("Uninstall it first, in '\n      + 'Settings > Apps > Installed apps")
        self.assertNotIn(-1, [no_key, unreadable, message])
        self.assertLess(no_key, unreadable)
        self.assertLess(unreadable, message)
        self.assertLess(message, code.find("else if ComparePackedVersion"))  # refused before versions are compared


class DebPackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control = read("packaging/deb/control")
        cls.fields = dict(re.findall(r"^([\w-]+): (.*)$", cls.control, re.M))  # a long description's lines start with a space

    def test_its_files_are_the_control_file_and_the_desktop_entry_and_no_maintainer_scripts(self):
        self.assertEqual(sorted(path.name for path in (ROOT / "packaging" / "deb").iterdir()), ["control", "mtg-sim.desktop"])

    def test_one_package_name_in_every_version_for_amd64(self):
        self.assertEqual(self.fields["Package"], "mtg-sim")  # never change it: apt upgrades the installed app by it
        self.assertEqual(self.fields["Architecture"], "amd64")
        self.assertEqual(self.fields["Version"], "@VERSION@")  # build.yml puts the version in pyproject.toml there

    def test_it_names_the_project_and_its_repo_and_no_person(self):
        # a mailbox, as dpkg expects, and GitHub's noreply address rather than a person's
        self.assertRegex(self.fields["Maintainer"], r"^mtg_sim project <[\w.+-]+@users\.noreply\.github\.com>$")
        self.assertNotIn("http", self.fields["Maintainer"])
        self.assertEqual(self.fields["Homepage"], "https://github.com/DaHokeyPokey/mtg_sim")

    def test_it_depends_on_the_libraries_ci_installs_for_qt_and_the_two_qt_needs_on_x11(self):
        ci = re.search(r"apt-get install -y --no-install-recommends (.*)\n", read(".github/workflows/ci.yml"))[1].split()
        self.assertEqual(self.fields["Depends"].split(", "), [*ci, "libxcb-cursor0", "libxkbcommon-x11-0"])

    def test_its_description_says_java_and_forge_are_not_in_it(self):
        description = self.control.split("\nDescription: ", 1)[1]
        self.assertRegex(description, r"^[^\n]+\n( [^\n]+\n)+$")  # a summary line, then the long description
        self.assertIn("Java 17", description)
        self.assertIn("Forge", description)

    def test_the_desktop_entry_starts_the_command_from_the_app_menu(self):
        self.assertIn('self.setWindowTitle("Sealed deck sim")', read("desktop/window.py"))
        [group, *lines] = read("packaging/deb/mtg-sim.desktop").splitlines()
        self.assertEqual(group, "[Desktop Entry]")
        self.assertEqual(dict(line.split("=", 1) for line in lines),
                         {"Type": "Application", "Name": "Sealed deck sim", "Exec": "mtg-sim",
                          "Icon": "mtg-sim",  # build.yml installs desktop/mtg-sim.png under that name
                          "StartupWMClass": "mtg_sim", "Terminal": "false", "Categories": "Game;CardGame;"})


class AppIconTest(unittest.TestCase):
    """The app's own icon, the PSL icon: the PNG the app and the .deb use, and the .ico the Windows build draws from it.
    tests/test_desktop_look.py checks the PNG itself."""

    def test_the_icon_and_the_ico_drawn_from_it_are_all_rights_reserved_and_the_app_does_not_carry_the_notice(self):
        self.assertTrue((ROOT / "desktop" / "mtg-sim.png").is_file())  # tests/test_desktop_look.py decodes it
        notice = read("desktop/mtg-sim-LICENSE.txt")  # named like the fonts' *-OFL.txt
        for words in "desktop/mtg-sim.png", "the PSL icon", "dist/mtg_sim.ico", "every image drawn from it", \
                "Copyright 2027 DaHokeyPokey. All rights reserved. Distributed only with this app.":
            self.assertIn(words, notice)
        self.assertNotIn("mtg-sim-LICENSE", read("packaging/mtg_sim.spec"))  # the built app carries only what it uses

    def test_the_ico_holds_each_png_with_its_size(self):
        ico = runpy.run_path(str(ROOT / "packaging" / "ico.py"))["ico"]
        pngs = {16: b"\x89PNG sixteen", 48: b"\x89PNG forty-eight", 256: b"\x89PNG two hundred and fifty-six"}
        data = ico(pngs)
        self.assertEqual(struct.unpack_from("<HHH", data), (0, 1, 3))  # reserved, an icon, 3 images
        offset = 6 + 3 * 16  # the PNGs follow the header and the 3 entries, in order
        for index, (size_byte, png) in enumerate(zip((16, 48, 0), pngs.values())):  # 0 is 256
            with self.subTest(size_byte):
                # width, height, no palette, reserved, 1 plane, 32 bits per pixel, the PNG's length and offset
                self.assertEqual(struct.unpack_from("<BBBBHHII", data, 6 + index * 16),
                                 (size_byte, size_byte, 0, 0, 1, 32, len(png), offset))
                self.assertEqual(data[offset:offset + len(png)], png)
                offset += len(png)
        self.assertEqual(len(data), offset)

    def test_the_spec_bundles_the_png_and_gives_the_exe_the_ico_it_draws_from_it(self):
        self.assertIn('ICON = Path(__file__).parent / "mtg-sim.png"', read("desktop/look.py"))  # where the app reads it
        spec = read("packaging/mtg_sim.spec")
        for words in ('ICON = ROOT / "desktop" / "mtg-sim.png"', '(str(ICON), "desktop")',
                      'ico = runpy.run_path(str(Path(SPECPATH) / "ico.py"))["ico"]',
                      "for size in (16, 24, 32, 48, 256)", "icon=icon"):
            self.assertIn(words, spec)
        self.assertNotIn("Svg", spec)
        # a build stops with a plain message, rather than give the .exe and setup a blank or broken icon
        BuildWorkflowTest.assert_in_order(
            self, spec, "source, pngs = QImage(str(ICON)), {}\n",
            "if source.isNull() or source.width() != source.height() or source.width() < 256:\n",
            '''sys.exit(f"The app's icon, {ICON}, must be a square PNG of at least 256 x 256 pixels.")''',
            "image = source.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,\n",
            "Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_ARGB32)\n",
            'if not image.save(buffer, "PNG"):\n',
            '''sys.exit(f"The app's icon couldn't be written as a {size} px PNG.")''',
            'Path(DISTPATH) / "mtg_sim.ico"')
        self.assertLess(spec.index('if sys.platform == "win32"'), spec.index('Path(DISTPATH) / "mtg_sim.ico"'))  # Windows only


class BuildWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github/workflows/build.yml")
        cls.job = jobs(cls.workflow)["build"]
        cls.steps = re.split(r"\n      - ", cls.job)

    def step(self, name):
        [step] = [step for step in self.steps if step.startswith(f"name: {name}\n")]
        return step

    def test_release_yml_can_call_it_and_it_only_reads(self):
        self.assertRegex(self.workflow, r"\non:\n(  .*\n|\n)*  workflow_call:( #.*)?\n")
        self.assertIn("\npermissions:\n  contents: read\n", self.workflow)
        self.assertNotIn(": write", self.workflow)

    def test_every_action_is_pinned(self):
        assert_actions_pinned(self, self.workflow)

    def test_the_version_passed_to_iscc_and_dpkg_deb_is_the_one_in_pyproject_toml(self):
        step = self.step("The version in pyproject.toml")
        self.assertNotIn("if:", step)  # on both systems
        code = textwrap.dedent(re.search(r"version=\$\(python - <<'EOF'\n(.*?\n) *EOF\n", step, re.S)[1])
        printed = io.StringIO()
        with contextlib.chdir(ROOT), contextlib.redirect_stdout(printed):
            exec(code, {})
        with open(ROOT / "pyproject.toml", "rb") as file:
            self.assertEqual(printed.getvalue(), tomllib.load(file)["project"]["version"])
        self.assertIn('echo "VERSION=$version" >> "$GITHUB_ENV"', step)
        self.assertIn('\n          iscc /DAppVersion="$VERSION" ' + r"'packaging\mtg_sim.iss'", self.step("Build the installer"))
        self.assertIn('\n          for version in "$VERSION" 0.0.0; do', self.step("Build the .deb"))
        for name in "Build the installer", "Build the .deb":
            self.assertLess(self.steps.index(step), self.steps.index(self.step(name)), name)

    def assert_in_order(self, step, *parts):
        for part in parts:
            self.assertIn(part, step)
        at = [step.index(part) for part in parts]
        self.assertEqual(at, sorted(at), parts)

    def test_the_windows_job_upgrades_reinstalls_refuses_and_uninstalls_the_installer(self):
        names = ["Build the installer", "Install the older setup first",
                 "Upgrade it to this version, and the installed app starts and ends by itself, offscreen",
                 "Install it again over itself, and the app still starts", "An older setup refuses to replace it",
                 "Setup refuses when the installed version is missing or can't be read",
                 "The uninstaller removes the app and leaves the user's settings", "Keep the installer for release.yml"]
        order = [self.steps.index(self.step(name)) for name in names]
        self.assertEqual(order, sorted(order))
        self.assertLess(self.steps.index(self.step("The built app starts and ends by itself, offscreen")), order[0])
        for name in names:
            self.assertIn("if: runner.os == 'Windows'\n", self.step(name), name)
        self.assertIn('MSYS_NO_PATHCONV: "1"', self.job)  # Git Bash passes /VERYSILENT, /D..., /v and /f on as they are
        self.assertIn(rf"APP_KEY: 'HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID[1:]}_is1'", self.job)

        older = "dist/mtg-sim-0.0.0-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
        install = '"dist/mtg-sim-$VERSION-setup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART'
        start = 'timeout 120 "$(cygpath "$LOCALAPPDATA")/Programs/Sealed deck sim/mtg_sim.exe" --self-test'
        setting = r"'HKCU\Software\mtg_sim\mtg_sim' /v ci-planted"  # where the app keeps its settings

        def registered(version):
            return f'reg query "$APP_KEY" /v DisplayVersion | grep -E "REG_SZ +{version}\\s*$"'

        self.assertIn(r"""iscc /DAppVersion=0.0.0 'packaging\mtg_sim.iss'""", self.step(names[0]))
        self.assert_in_order(self.step(names[1]), f"reg add {setting} /d kept /f", older + "\n", registered(r"0\.0\.0"))
        self.assert_in_order(self.step(names[2]), install, registered("$VERSION"),
                             'test -f "$(cygpath "$APPDATA")/Microsoft/Windows/Start Menu/Programs/Sealed deck sim.lnk"',
                             start)
        self.assert_in_order(self.step(names[3]), install, start)
        self.assert_in_order(self.step(names[4]), older + " || code=$?", 'if [ "$code" != 1 ]; then',
                             registered("$VERSION"))

        unknown = self.step(names[5])
        self.assert_in_order(unknown, 'for setup in dist/mtg-sim-0.0.0-setup.exe "dist/mtg-sim-$VERSION-setup.exe"; do',
                             '"$setup" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART || code=$?', 'if [ "$code" != 1 ]; then')
        self.assert_in_order(unknown, 'touch -d @946684800 "$exe"', 'reg delete "$APP_KEY" /v DisplayVersion /f',
                             'if reg query "$APP_KEY" /v DisplayVersion; then',
                             'reg add "$APP_KEY" /v DisplayVersion /d not-a-version /f', registered("not-a-version"),
                             'reg add "$APP_KEY" /v DisplayVersion /d "$VERSION" /f',
                             'if [ "$(stat -c %Y "$exe")" != 946684800 ]; then')
        self.assertEqual(unknown.count("\n          refused\n"), 2)  # once with the version deleted, once malformed

        self.assert_in_order(self.step(names[6]), '"$app/unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART',
                             'test ! -e "$app/mtg_sim.exe"', f'reg query {setting} | grep -E "REG_SZ +kept\\s*$"')

        keep = self.step(names[7])
        self.assertRegex(keep, rf"uses: actions/upload-artifact{PIN}\n")
        self.assertIn("name: installer\n", keep)
        self.assertIn("path: dist/mtg-sim-${{ env.VERSION }}-setup.exe\n", keep)
        self.assertIn("if-no-files-found: error", keep)

    def test_the_windows_job_upgrades_the_older_app_while_it_is_open(self):
        # README: setup "offers to close the app if it's open"; the in-app update (#85) starts setup and then closes.
        step = self.step("Setup closes the older app when it's open and upgrades it")
        at = self.steps.index(step)
        self.assertLess(self.steps.index(self.step("The uninstaller removes the app and leaves the user's settings")), at)
        self.assertLess(at, self.steps.index(self.step("Keep the installer for release.yml")))
        self.assertIn("if: runner.os == 'Windows'\n", step)

        [older] = re.findall(r".*mtg-sim-0\.0\.0-setup\.exe.*", step)
        [upgrade] = re.findall(r".*mtg-sim-\$env:VERSION-setup\.exe.*", step)
        for flag in "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART":
            self.assertIn(flag, older)
        for flag in "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/LOG=":
            self.assertIn(flag, upgrade)  # /CLOSEAPPLICATIONS: the user's "close the apps" on setup's page

        # The installed app, with a real window: QT_QPA_PLATFORM is dropped for it alone, so the self-test stays offscreen.
        self.assertIn(r"$env:LOCALAPPDATA\Programs\Sealed deck sim\mtg_sim.exe", step)
        self.assertRegex(step, r"\.Environment\.Remove\('QT_QPA_PLATFORM'\)")
        self.assertNotIn("$env:QT_QPA_PLATFORM", step)

        checks = [re.escape(older), r"\.Environment\.Remove\('QT_QPA_PLATFORM'\)", r"MainWindowHandle",  # open, then setup
                  re.escape(upgrade), r"\$code -ne 0", r"-not \$app\.HasExited",  # the PID this step started has ended
                  r"LastWriteTimeUtc -eq \$planted",  # setup replaced the app's file
                  r"DisplayVersion[\s\S]*?-ne \$env:VERSION", r"'--self-test'"]
        at = 0
        for check in checks:  # each one after the one before
            found = re.compile(check).search(step, at)
            self.assertIsNotNone(found, check)
            at = found.end()

        [planted] = re.findall(r"\$planted = (\[datetime\]::new\(.*?\))", step)
        self.assertTrue(planted.endswith(", [System.DateTimeKind]::Utc)"), planted)  # pwsh takes a string 'Utc' for milliseconds

        # Every wait the step needs is there, each with a positive bound: a deleted wait or -1 could hang the job.
        positive = r"[1-9]\d*"
        self.assertEqual(re.findall(r"WaitForExit\((.*?)\)", step), ["$seconds * 1000"])  # in Invoke-Program
        invoked = [call.split(" # ")[0].split()[-1] for call in re.findall(r"= Invoke-Program (.*)", step)]
        self.assertEqual(len(invoked), 3, invoked)  # the older setup, this version's setup and the self-test
        self.assertTrue(all(re.fullmatch(positive, seconds) for seconds in invoked), invoked)
        waited = re.findall(r"Wait-Until\s+(\S+)", step)
        self.assertEqual(len(waited), 2, waited)  # for the uninstaller to unregister the app, then for the app's window
        self.assertTrue(all(re.fullmatch(positive, seconds) for seconds in waited), waited)
        self.assertNotRegex(step, r"-Wait\b|Wait-Process(?!.*-Timeout)")

        # The app this step started is stopped whatever happens.
        self.assertRegex(step, r"(?s)\} finally \{.*\$app.*\.Kill\(")
        self.assertRegex(step, r"Get-Content \$log")  # setup's log, when the step fails
        self.assertIn("::error::", step)

    def test_the_ubuntu_job_installs_upgrades_and_removes_the_deb(self):
        names = ["Build the .deb", "Install the older .deb first",
                 "Upgrade the .deb to this version, and the installed app starts and ends by itself, offscreen",
                 "Removing the .deb removes the app and leaves the user's settings", "Keep the .deb for release.yml"]
        order = [self.steps.index(self.step(name)) for name in names]
        self.assertEqual(order, sorted(order))
        self.assertLess(self.steps.index(self.step("The built app starts and ends by itself, offscreen")), order[0])
        for name in names:
            self.assertIn("if: runner.os == 'Linux'\n", self.step(name), name)

        build = self.step(names[0])
        icons = "/usr/share/icons/hicolor/256x256/apps"  # where the menu entry's Icon=mtg-sim is found
        self.assert_in_order(build, 'for version in "$VERSION" 0.0.0; do',  # and an older one, to upgrade from
                             'root="build/deb/$version"',
                             'mkdir -p "$root/DEBIAN" "$root/opt" "$root/usr/bin" "$root/usr/share/applications" '
                             f'"$root{icons}"\n',
                             'sed "s/@VERSION@/$version/" packaging/deb/control > "$root/DEBIAN/control"',
                             'cp -a dist/mtg_sim "$root/opt/mtg-sim"',
                             'ln -s /opt/mtg-sim/mtg_sim "$root/usr/bin/mtg-sim"',
                             'cp packaging/deb/mtg-sim.desktop "$root/usr/share/applications/"',
                             f'cp desktop/mtg-sim.png "$root{icons}/"',
                             'dpkg-deb --root-owner-group --build "$root" "dist/mtg-sim_${version}_amd64.deb"')
        self.assertEqual(build.count("$root/DEBIAN"), 2)  # it holds only the control file: no maintainer scripts

        settings = "~/.config/mtg_sim/mtg_sim.conf"  # where QSettings("mtg_sim", "mtg_sim") keeps them on Linux

        def installed(version):
            return f"""test "$(dpkg-query -W -f='${{Version}}' mtg-sim)" = {version}"""

        self.assert_in_order(self.step(names[1]), "mkdir -p ~/.config/mtg_sim\n",
                             rf"printf '[General]\nci-planted=kept\n' > {settings}",  # a setting of the user's
                             "sudo apt-get install -y ./dist/mtg-sim_0.0.0_amd64.deb\n", installed("0.0.0"))
        self.assert_in_order(self.step(names[2]), 'sudo apt-get install -y "./dist/mtg-sim_${VERSION}_amd64.deb"\n',
                             installed('"$VERSION"'), 'test "$(command -v mtg-sim)" = /usr/bin/mtg-sim\n',
                             "test -f /usr/share/applications/mtg-sim.desktop\n", f"test -f {icons}/mtg-sim.png\n",
                             "timeout 120 mtg-sim --self-test")
        self.assert_in_order(self.step(names[3]), "sudo apt-get remove -y mtg-sim\n", "test ! -e /opt/mtg-sim\n",
                             "test ! -L /usr/bin/mtg-sim\n", "test ! -e /usr/share/applications/mtg-sim.desktop\n",
                             f"test ! -e {icons}/mtg-sim.png\n", f"grep -Fx ci-planted=kept {settings}")

        keep = self.step(names[4])
        self.assertRegex(keep, rf"uses: actions/upload-artifact{PIN}\n")
        # at the installer's pin too: Dependabot bumps them together
        self.assertEqual(len(set(re.findall(rf"uses: actions/upload-artifact({PIN})\n", self.workflow))), 1)
        self.assertIn("name: deb\n", keep)
        self.assertIn("path: dist/mtg-sim_${{ env.VERSION }}_amd64.deb\n", keep)  # not the 0.0.0 one
        self.assertIn("if-no-files-found: error", keep)


class ReleaseWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github/workflows/release.yml")
        cls.jobs = jobs(cls.workflow)

    def test_the_installer_and_the_deb_are_built_from_the_tag_after_the_tag_check_then_attached(self):
        self.assertEqual(list(self.jobs), ["check", "build", "release"])
        self.assertIn("Check the tag matches the version in pyproject.toml", self.jobs["check"])
        self.assertIn("needs: check\n", self.jobs["build"])
        self.assertIn("uses: ./.github/workflows/build.yml\n", self.jobs["build"])
        release = self.jobs["release"]
        self.assertIn("needs: build\n", release)
        downloads = re.findall(rf"uses: actions/download-artifact({PIN})\n"
                               r"        with:\n          name: ([\w-]+)\n          path: ([\w-]+)\n", release)
        self.assertEqual([(name, path) for _, name, path in downloads], [("installer", "installer"), ("deb", "deb")])
        self.assertEqual(len({pin for pin, _, _ in downloads}), 1)  # both at one pin: Dependabot bumps them together
        self.assertRegex(release, r'gh release create "\$TAG" .*"installer/mtg-sim-\$\{TAG#v\}-setup\.exe" '
                                  r'"deb/mtg-sim_\$\{TAG#v\}_amd64\.deb" SHA256SUMS\n')

    def test_the_release_attaches_sha256sums_of_the_installer_and_the_deb_it_attaches(self):
        # sha256sum run in each file's folder, so each line has the bare name of the file as attached
        release = self.jobs["release"]
        made = release.index('(cd installer && sha256sum "mtg-sim-${TAG#v}-setup.exe") > SHA256SUMS\n')
        added = release.index('(cd deb && sha256sum "mtg-sim_${TAG#v}_amd64.deb") >> SHA256SUMS\n')
        self.assertLess(made, added)
        self.assertLess(added, release.index("gh release create"))
        self.assertEqual(re.findall(r">+ *SHA256SUMS", release), ["> SHA256SUMS", ">> SHA256SUMS"])  # nothing else writes it

    def test_only_the_job_that_uploads_can_write(self):
        self.assertIn("\npermissions: {}\n", self.workflow)
        self.assertEqual(self.workflow.count("contents: write"), 1)
        self.assertIn("permissions:\n      contents: write", self.jobs["release"])
        for name in "check", "build":
            self.assertIn("permissions:\n      contents: read\n", self.jobs[name], name)

    def test_every_action_is_pinned(self):
        assert_actions_pinned(self, self.workflow)


class ReadmeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.readme = read("README.md")

    def test_the_desktop_app_section_says_the_icon_is_the_psl_icon_and_all_rights_reserved(self):
        self.assertIn("The app's icon (`desktop/mtg-sim.png`) is the PSL icon, all rights reserved, with its notice in "
                      "`desktop/mtg-sim-LICENSE.txt`.", heading(self.readme, "Desktop app"))

    def test_the_windows_install_offers_a_desktop_shortcut_ticked_by_default(self):
        self.assertIn("and adds **Sealed deck sim** to the Start menu. Setup also offers a desktop shortcut, ticked by "
                      "default.", heading(self.readme, "Install on Windows"))

    def test_the_install_section_covers_smartscreen_java_and_forge(self):
        install = heading(self.readme, "Install on Windows")
        for words in "`mtg-sim-X.Y.Z-setup.exe`", "SmartScreen", "**More info**", "**Run anyway**", "Java 17", "Forge":
            self.assertIn(words, install)

    def test_the_ci_section_claims_only_what_the_uninstall_check_proves(self):
        [sentence] = [s for s in heading(self.readme, "Continuous integration").split(". ") if "uninstalls" in s]
        self.assertIn("`mtg_sim.exe`", sentence)  # CI checks that file, not all of the app's files
        self.assertNotIn("files", sentence)
        self.assertIn("still has its value", sentence)

    def test_the_ci_section_claims_what_the_upgrade_with_the_app_open_checks_after_the_uninstall(self):
        sentences = heading(self.readme, "Continuous integration").split(". ")
        [sentence] = [s for s in sentences if "while it's open" in s]
        for words in ("`0.0.0` setup again", "with a window", "the app it opened has closed", "`mtg_sim.exe` was replaced",
                      "the new version is registered", "`--self-test`"):
            self.assertIn(words, sentence)
        self.assertNotIn("files", sentence)  # CI checks that file, not all of the app's files
        [uninstall] = [s for s in sentences if "uninstalls" in s]
        self.assertLess(sentences.index(uninstall), sentences.index(sentence))  # the job's order
        self.assertFalse(uninstall.startswith("Last"))

    def test_the_ubuntu_install_section_covers_the_versions_apt_java_and_forge(self):
        install = heading(self.readme, "Install on Ubuntu")
        for words in ("`mtg-sim_X.Y.Z_amd64.deb`", "Ubuntu 26.04", "`ubuntu-latest`", "\nsudo apt install ./mtg-sim_X.Y.Z_amd64.deb\n",
                      "`/opt/mtg-sim`", "`mtg-sim`", "Java 17", "Forge", "`ANTHROPIC_API_KEY`", "`sudo apt remove mtg-sim`"):
            self.assertIn(words, install)

    def test_no_line_says_to_keep_the_api_key_in_a_startup_file_or_an_account_variable(self):
        for line in self.readme.splitlines():
            if "ANTHROPIC_API_KEY" in line:
                for words in (".profile", ".bashrc", ".zshrc", "environment.d", "/etc/environment",
                              "Edit environment variables", "setx", "SetEnvironmentVariable"):
                    self.assertNotIn(words, line)

    def test_a_menu_launch_sees_only_the_sessions_environment_so_the_key_comes_from_a_terminal_launch(self):
        for title, menu, environment, terminal, command in (
                ("Install on Windows", "the Start menu", "your user account's", "a PowerShell terminal",
                 r'`& "$env:LOCALAPPDATA\Programs\Sealed deck sim\mtg_sim.exe"`'),
                ("Install on Ubuntu", "the app menu", "your desktop session's", "a terminal", "`mtg-sim`")):
            install = heading(self.readme, title)
            self.assertIn(f"Started from {menu}, it sees only {environment} environment, not a variable set in a terminal.",
                          install, title)
            self.assertIn(f"start it from {terminal} where `ANTHROPIC_API_KEY` is set, as in [Run it](#run-it): {command}.",
                          install, title)
            # the terminal's later commands get the key too, so it isn't for one launch
            self.assertIn("The variable stays available to later commands in that terminal until you clear it or close the "
                          "terminal.", install, title)
            # the app starts Java and Forge without clearing its environment, so they get the key too
            self.assertIn("A secret manager can set the key for this launch without setting it in your terminal. "
                          "Programs the app starts, including Forge, can inherit it.", install, title)
            self.assertNotIn("to the app alone", install, title)
            for words in "one launch", "single launch":
                self.assertNotIn(words, install, title)

    def test_the_install_sections_say_to_enter_the_key_in_settings_and_that_the_environments_wins(self):
        for title, kept in (("Install on Windows", "The app keeps it in Credential Manager, for your user account on "
                                                   "this PC, and gives it only to its requests to Claude."),
                            ("Install on Ubuntu", "The app can't save it on Ubuntu yet, so it uses it only until you "
                                                  "close the app.")):
            install = heading(self.readme, title)
            self.assertIn(f"Enter your API key in **File > Settings**. {kept} A key in `ANTHROPIC_API_KEY` still "
                          "works, and wins over the one in Settings.", install, title)
        settings = next(line for line in self.readme.splitlines() if line.startswith("**File > Settings**"))
        for words in ("**Save key**", "**Remove key**", "never shown", "Credential Manager", "never in these settings",
                      "Forge and the update installer never get"):
            self.assertIn(words, settings)
        self.assertNotIn("never saves it", settings)

    def test_the_windows_upgrade_offers_to_close_the_app_as_the_restart_manager_does(self):
        [upgrade] = [line for line in heading(self.readme, "Install on Windows").splitlines() if line.startswith("- **Upgrade**")]
        self.assertIn("It offers to close the app if it's open,", upgrade)  # CloseApplications=yes asks first, unless silent
        self.assertNotIn("It closes the app", upgrade)

    def test_the_ci_section_claims_only_what_the_removal_check_proves(self):
        [sentence] = [s for s in heading(self.readme, "Continuous integration").split(". ") if "removes the package" in s]
        for words in "`/opt/mtg-sim`", "`mtg-sim` command", "menu entry", "still has its value":
            self.assertIn(words, sentence)

    def test_building_the_installer_names_the_inno_setup_version_it_needs(self):
        self.assertIn("Inno Setup 6.3 or later", heading(self.readme, "Build the app folder"))  # for x64compatible

    def test_the_release_checklist_says_to_check_the_installer_and_the_deb(self):
        checks = heading(self.readme, "Releases")
        self.assertRegex(checks, r"\n\d\. Check the release on GitHub\..*`mtg-sim-X\.Y\.Z-setup\.exe`.*`mtg-sim_X\.Y\.Z_amd64\.deb`"
                                 r".*`SHA256SUMS`.*\*\*Help > Check for updates\*\*")

    def test_the_update_section_covers_the_app_and_updating_by_hand(self):
        self.assertIn('CHECK_FOR_UPDATES = "Check for &updates..."', read("desktop/window.py"))  # in the Help menu
        update = heading(self.readme, "Update the app")
        for words in ("**Help > Check for updates**", "only when you click it", "never the API key", "`SHA256SUMS`",
                      "deleted and nothing runs", "a broken download", "asks, then starts the installer and closes",
                      "While Claude builds decks or a test runs, it doesn't start the installer",
                      "choose **Install and close** again", "without `ANTHROPIC_API_KEY`",
                      "`sudo apt install`", "never asks for admin rights", "By hand",
                      "[Install on Windows](#install-on-windows)", "[Install on Ubuntu](#install-on-ubuntu)",
                      "settings, matchups and `run/` folders stay"):
            self.assertIn(words, update)
        for title in "Install on Windows", "Install on Ubuntu":
            self.assertIn("[Update the app](#update-the-app)", heading(self.readme, title), title)

    def test_the_app_folder_holds_pyproject_toml_for_the_version_and_the_self_test_reads_it(self):
        folder = heading(self.readme, "Build the app folder")
        self.assertIn("the fonts with their licenses, the app's icon (`desktop/mtg-sim.png`) and `pyproject.toml` for "
                      "the app's version", folder)
        self.assertIn("ends with code 0, or with 1 if the fonts didn't load, if the icon couldn't be drawn, or if the "
                      "app's version couldn't be read from that `pyproject.toml` or isn't three numbers, X.Y.Z.", folder)

    def test_the_windows_build_draws_the_ico_and_the_deb_installs_the_icon(self):
        folder = heading(self.readme, "Build the app folder")
        self.assertIn("On Windows the build also draws `dist/mtg_sim.ico` from the icon, for the `.exe` and the "
                      "installer.", folder)
        self.assertIn("and the icon in `/usr/share/icons/hicolor/256x256/apps`", folder)

    def test_the_ci_section_says_the_ubuntu_job_checks_the_icon_is_installed_and_removed(self):
        ci = heading(self.readme, "Continuous integration").split(". ")
        [installed] = [s for s in ci if "runs `mtg-sim --self-test`" in s]
        [removed] = [s for s in ci if "removes the package" in s]
        self.assertIn("the menu entry and the icon and runs", installed)
        self.assertIn("the menu entry and the icon are gone", removed)


if __name__ == "__main__":
    unittest.main()

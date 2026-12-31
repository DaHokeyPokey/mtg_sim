"""The Windows installer (#83): its Inno Setup script, the workflows that build and release it, and the README.

These read the checked-in files. build.yml's run on a pull request is what builds, installs and starts the installer."""
import contextlib
import io
import re
import textwrap
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "{{683C6BA2-B52E-41DA-A740-0482848989B4}"  # never change it: a newer setup finds the installed app by it
PINNED = re.compile(r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$", re.M)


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

    def test_a_start_menu_entry_named_like_the_window_and_no_desktop_icon(self):
        self.assertIn('self.setWindowTitle("Sealed deck sim")', read("desktop/window.py"))
        self.assertIn("AppName=Sealed deck sim", self.setup)
        self.assertEqual(section(self.script, "Icons"), [r'Name: "{autoprograms}\Sealed deck sim"; Filename: "{app}\mtg_sim.exe"'])
        self.assertIsNone(section(self.script, "Tasks"))
        self.assertNotRegex(self.script, r"(?i)desktop\}")

    def test_it_closes_the_running_app_before_replacing_its_files(self):
        self.assertIn("CloseApplications=yes", self.setup)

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

    def test_the_version_passed_to_iscc_is_the_one_in_pyproject_toml(self):
        step = self.step("Build the installer")
        code = textwrap.dedent(re.search(r"version=\$\(python - <<'EOF'\n(.*?\n) *EOF\n", step, re.S)[1])
        printed = io.StringIO()
        with contextlib.chdir(ROOT), contextlib.redirect_stdout(printed):
            exec(code, {})
        with open(ROOT / "pyproject.toml", "rb") as file:
            self.assertEqual(printed.getvalue(), tomllib.load(file)["project"]["version"])
        self.assertIn('echo "VERSION=$version" >> "$GITHUB_ENV"', step)
        self.assertIn('\n          iscc /DAppVersion="$version" ' + r"'packaging\mtg_sim.iss'", step)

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
        self.assertIn("uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2", keep)
        self.assertIn("name: installer\n", keep)
        self.assertIn("path: dist/mtg-sim-${{ env.VERSION }}-setup.exe\n", keep)
        self.assertIn("if-no-files-found: error", keep)


class ReleaseWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github/workflows/release.yml")
        cls.jobs = jobs(cls.workflow)

    def test_the_installer_is_built_from_the_tag_after_the_tag_check_then_attached(self):
        self.assertEqual(list(self.jobs), ["check", "build", "release"])
        self.assertIn("Check the tag matches the version in pyproject.toml", self.jobs["check"])
        self.assertIn("needs: check\n", self.jobs["build"])
        self.assertIn("uses: ./.github/workflows/build.yml\n", self.jobs["build"])
        release = self.jobs["release"]
        self.assertIn("needs: build\n", release)
        self.assertIn("uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2", release)
        self.assertIn("name: installer\n", release)
        self.assertRegex(release, r'gh release create "\$TAG" .*"installer/mtg-sim-\$\{TAG#v\}-setup\.exe"\n')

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

    def test_the_install_section_covers_smartscreen_java_and_forge(self):
        install = heading(self.readme, "Install on Windows")
        for words in "`mtg-sim-X.Y.Z-setup.exe`", "SmartScreen", "**More info**", "**Run anyway**", "Java 17", "Forge":
            self.assertIn(words, install)

    def test_the_ci_section_claims_only_what_the_uninstall_check_proves(self):
        [sentence] = [s for s in heading(self.readme, "Continuous integration").split(". ") if "uninstalls" in s]
        self.assertIn("`mtg_sim.exe`", sentence)  # CI checks that file, not all of the app's files
        self.assertNotIn("files", sentence)
        self.assertIn("still has its value", sentence)

    def test_building_the_installer_names_the_inno_setup_version_it_needs(self):
        self.assertIn("Inno Setup 6.3 or later", heading(self.readme, "Build the app folder"))  # for x64compatible

    def test_the_release_checklist_says_to_check_the_installer(self):
        self.assertRegex(heading(self.readme, "Releases"), r"\n\d\. Check the release on GitHub\..*`mtg-sim-X\.Y\.Z-setup\.exe`")


if __name__ == "__main__":
    unittest.main()

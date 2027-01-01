"""The Windows installer (#83) and the Ubuntu package (#84): their checked-in files, the workflows that build and
release them, and the README.

These read the checked-in files. build.yml's run on a pull request is what builds, installs and starts them."""
import contextlib
import io
import json
import os
import re
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest import mock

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


def run_python(step, heredoc, files, env):
    """Run the Python of a workflow step's heredoc (heredoc is its first line, the one that starts it) in a new folder
    holding files ({name: text}), with env added to the environment. Returns its exit code, what it printed, and the
    folder's files as they are then."""
    code = textwrap.dedent(re.search(rf"{re.escape(heredoc)}\n(.*?\n) *EOF(?:\n|\Z)", step, re.S)[1])
    printed = io.StringIO()
    with tempfile.TemporaryDirectory() as folder:
        for name, text in files.items():
            with open(Path(folder) / name, "w", encoding="utf-8", newline="") as file:
                file.write(text)
        with contextlib.chdir(folder), contextlib.redirect_stdout(printed), mock.patch.dict(os.environ, env):
            try:
                exec(code, {})
                ended = 0
            except SystemExit as exit:
                ended = exit.code
        kept = {path.name: path.read_bytes().decode("utf-8") for path in Path(folder).iterdir()}  # line ends as written
    return ended, printed.getvalue(), kept


def step_of(job, name):
    """A job's step by its name."""
    [step] = [step for step in re.split(r"\n      - ", job) if step.startswith(f"name: {name}\n")]
    return step


def assert_in_order(test, text, *parts):
    for part in parts:
        test.assertIn(part, text)
    at = [text.index(part) for part in parts]
    test.assertEqual(at, sorted(at), parts)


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

    def test_a_nightlys_four_numbers_are_compared_whole(self):
        # StrToVersion reads up to four numbers, a missing one as 0, and ComparePackedVersion compares all four: so
        # 0.1.0 (0.1.0.0) < 0.1.0.7 < 0.1.1 (0.1.1.0), as the app and dpkg order them. The script has no parsing of its
        # own that could drop the fourth.
        code = "\n".join(section(self.script, "Code"))
        self.assertEqual(re.findall(r"StrToVersion\(([^,]+),", code), ["'{#AppVersion}'", "Installed"])
        self.assertEqual(re.findall(r"ComparePackedVersion\((.*?)\)", code), ["InstalledVersion, ThisVersion"])
        self.assertEqual(re.findall(r"\b(Pos|Copy|StrToInt|PackVersionComponents|Delete)\(", code), [])
        self.assertIn("AppVersion={#AppVersion}", self.setup)  # DisplayVersion, as the upgrade reads it, and no
        self.assertNotIn("VersionInfoVersion", self.script)  # VersionInfoVersion: Inno takes AppVersion's four numbers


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


class SpecTest(unittest.TestCase):
    def test_the_exes_version_has_four_numbers_for_a_release_and_for_a_nightly(self):
        [numbers] = re.findall(r"^    numbers = (.*?)  #", read("packaging/mtg_sim.spec"), re.M)
        for version, expected in ("0.1.0", (0, 1, 0, 0)), ("0.1.0.7", (0, 1, 0, 7)):
            self.assertEqual(eval(numbers, {"VERSION": version}), expected, version)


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
                          "Icon": "applications-games",  # every icon theme has it; the app has no icon of its own yet
                          "Terminal": "false", "Categories": "Game;CardGame;"})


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

    def test_release_yml_names_the_version_to_build(self):
        self.assertRegex(self.workflow, r"\n  workflow_call:( #.*)?\n    inputs:\n      version:\n"
                                        r"        description: .*\n        type: string\n        required: true\n")
        step = self.step("The version release.yml asks for, in this run's pyproject.toml only")
        self.assertIn("if: inputs.version\n", step)  # a pull request's run or one by hand builds pyproject.toml's
        self.assertIn("env:\n          VERSION: ${{ inputs.version }}\n", step)  # never in the script itself
        # after uv sync --locked, which would refuse a pyproject.toml that uv.lock doesn't match, and before
        # PyInstaller puts pyproject.toml in the app, and the version for iscc and the .deb is read from it
        order = [self.steps.index(self.step(name)) for name in (
            "Install PySide6 and PyInstaller from uv.lock", "The version release.yml asks for, in this run's pyproject.toml only",
            "Build the app folder", "The version in pyproject.toml")]
        self.assertEqual(order, sorted(order))
        self.assertIn("uv run --no-sync pyinstaller", self.step("Build the app folder"))
        self.assertEqual(self.workflow.count("uv sync"), 1)
        self.assertNotRegex(self.workflow, r"\bgit (add|commit|push)\b")  # the version is never committed

    def write_version(self, version, pyproject):
        step = self.step("The version release.yml asks for, in this run's pyproject.toml only")
        return run_python(step, "python - <<'EOF'", {"pyproject.toml": pyproject}, {"VERSION": version})

    def test_the_version_from_release_yml_replaces_the_one_in_pyproject_toml_and_nothing_else(self):
        pyproject = read("pyproject.toml")
        for version in "0.1.0.7", "0.2.0":
            for line_end in "\n", "\r\n":  # as checked out on Ubuntu, and maybe on Windows
                with self.subTest(version, line_end=repr(line_end)):
                    before = pyproject.replace("\n", line_end)
                    ended, printed, kept = self.write_version(version, before)
                    self.assertEqual(ended, 0, printed)
                    self.assertEqual(tomllib.loads(kept["pyproject.toml"].replace("\r\n", "\n"))["project"]["version"],
                                     version)
                    self.assertEqual(kept["pyproject.toml"],
                                     re.sub(r'(?m)^version = "[^"\r\n]*"', f'version = "{version}"', before))

    def test_a_version_from_release_yml_that_is_not_X_Y_Z_or_X_Y_Z_N_fails_the_build(self):
        pyproject = read("pyproject.toml")
        for version in "0.1", "0.1.0.7.1", "0.1.0\n", " 0.1.0", "0.1.0-beta", '0.1.0"\nname = "x', "v0.1.0", "0.1.٧.0", "":
            with self.subTest(version=version):
                ended, printed, kept = self.write_version(version, pyproject)
                self.assertEqual(ended, 1)
                self.assertTrue(printed.startswith("::error::"), printed)
                self.assertEqual(kept["pyproject.toml"], pyproject)

    def test_a_pyproject_toml_without_exactly_one_version_line_fails_the_build(self):
        for pyproject in '[project]\nname = "mtg-sim"\n', '[project]\nversion = "0.1.0"\n[tool.x]\nversion = "1.0.0"\n':
            with self.subTest(pyproject=pyproject):
                ended, printed, kept = self.write_version("0.1.0.7", pyproject)
                self.assertEqual(ended, 1)
                self.assertTrue(printed.startswith("::error::"), printed)
                self.assertEqual(kept["pyproject.toml"], pyproject)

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
        self.assert_in_order(build, 'for version in "$VERSION" 0.0.0; do',  # and an older one, to upgrade from
                             'root="build/deb/$version"',
                             'mkdir -p "$root/DEBIAN" "$root/opt" "$root/usr/bin" "$root/usr/share/applications"',
                             'sed "s/@VERSION@/$version/" packaging/deb/control > "$root/DEBIAN/control"',
                             'cp -a dist/mtg_sim "$root/opt/mtg-sim"',
                             'ln -s /opt/mtg-sim/mtg_sim "$root/usr/bin/mtg-sim"',
                             'cp packaging/deb/mtg-sim.desktop "$root/usr/share/applications/"',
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
                             "test -f /usr/share/applications/mtg-sim.desktop\n", "timeout 120 mtg-sim --self-test")
        self.assert_in_order(self.step(names[3]), "sudo apt-get remove -y mtg-sim\n", "test ! -e /opt/mtg-sim\n",
                             "test ! -L /usr/bin/mtg-sim\n", "test ! -e /usr/share/applications/mtg-sim.desktop\n",
                             f"grep -Fx ci-planted=kept {settings}")

        keep = self.step(names[4])
        self.assertRegex(keep, rf"uses: actions/upload-artifact{PIN}\n")
        # at the installer's pin too: Dependabot bumps them together
        self.assertEqual(len(set(re.findall(rf"uses: actions/upload-artifact({PIN})\n", self.workflow))), 1)
        self.assertIn("name: deb\n", keep)
        self.assertIn("path: dist/mtg-sim_${{ env.VERSION }}_amd64.deb\n", keep)  # not the 0.0.0 one
        self.assertIn("if-no-files-found: error", keep)


class ReleaseWorkflowTest(unittest.TestCase):
    """release.yml: each push to nightly makes a nightly pre-release vX.Y.Z.N, and each push to main the release
    vX.Y.Z from pyproject.toml."""

    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github/workflows/release.yml")
        cls.jobs = jobs(cls.workflow)

    def step(self, job, name):
        return step_of(self.jobs[job], name)

    def test_it_runs_on_each_push_to_nightly_and_main_and_never_for_a_tag(self):
        self.assertIn("\non:\n  push:\n    branches: [main, nightly]\n\n", self.workflow)
        self.assertNotRegex(self.workflow.split("\njobs:\n", 1)[0], r"tags|workflow_dispatch|pull_request")

    def test_every_push_gets_its_own_run_and_only_the_clean_up_waits_for_another(self):
        # A limit on the workflow or on check, build or release would drop a waiting run, and with it a merge's release.
        self.assertEqual(self.workflow.count("concurrency:"), 1)
        self.assertRegex(self.jobs["clean-up"], r"\n    concurrency:( #.*)?\n      group: release-nightly-cleanup\n"
                                                r"      cancel-in-progress: false\n")

    def test_the_version_is_checked_then_built_and_install_checked_then_released(self):
        self.assertEqual(list(self.jobs), ["check", "build", "release", "clean-up"])
        check = self.jobs["check"]
        self.assertIn("outputs:\n      version: ${{ steps.version.outputs.version }}\n", check)
        self.assertIn("id: version\n", self.step("check", "The version to release"))
        build = self.jobs["build"]
        self.assertIn("needs: check\n", build)
        self.assertIn("uses: ./.github/workflows/build.yml\n", build)  # which installs and starts them first
        self.assertIn("with:\n      version: ${{ needs.check.outputs.version }}\n", build)
        release = self.jobs["release"]
        self.assertIn("needs: [check, build]\n", release)
        self.assertIn("env:\n      TAG: v${{ needs.check.outputs.version }}\n", release)
        downloads = re.findall(rf"uses: actions/download-artifact({PIN})\n"
                               r"        with:\n          name: ([\w-]+)\n          path: ([\w-]+)\n", release)
        self.assertEqual([(name, path) for _, name, path in downloads], [("installer", "installer"), ("deb", "deb")])
        self.assertEqual(len({pin for pin, _, _ in downloads}), 1)  # both at one pin: Dependabot bumps them together

    def version(self, branch, pyproject, run_number="7"):
        """What the version step writes to GITHUB_OUTPUT on a push to branch: its exit code, what it printed, and the
        output."""
        step = self.step("check", "The version to release")
        for name, value in ("BRANCH", "${{ github.ref_name }}"), ("RUN_NUMBER", "${{ github.run_number }}"):
            self.assertIn(f"\n          {name}: {value}\n", step)
        ended, printed, kept = run_python(step, "python3 - <<'EOF'", {"pyproject.toml": pyproject, "output": ""},
                                          {"BRANCH": branch, "RUN_NUMBER": run_number, "GITHUB_OUTPUT": "output"})
        return ended, printed, kept["output"].replace("\r\n", "\n")  # written in text mode: \r\n on Windows

    def test_main_releases_pyproject_tomls_version_and_nightly_adds_the_run_number(self):
        self.assertEqual(self.version("main", '[project]\nversion = "0.1.0"\n'), (0, "", "version=0.1.0\n"))
        self.assertEqual(self.version("nightly", '[project]\nversion = "0.1.0"\n'), (0, "", "version=0.1.0.7\n"))
        self.assertEqual(self.version("nightly", '[project]\nversion = "0.10.2"\n', "123"), (0, "", "version=0.10.2.123\n"))
        with open(ROOT / "pyproject.toml", "rb") as file:
            version = tomllib.load(file)["project"]["version"]
        self.assertEqual(self.version("main", read("pyproject.toml"))[2], f"version={version}\n")

    def test_a_pyproject_toml_version_that_is_not_X_Y_Z_fails_the_release(self):
        for toml in '"0.1"', '"0.1.0.7"', '"0.1.0-beta"', '"v0.1.0"', '"0.1.0\\n"', '"0.1.٧"', "1":
            for branch in "main", "nightly":
                with self.subTest(toml, branch=branch):
                    ended, printed, output = self.version(branch, f"[project]\nversion = {toml}\n")
                    self.assertEqual((ended, output), (1, ""))
                    self.assertTrue(printed.startswith("::error::The version in pyproject.toml, "), printed)
                    self.assertIn(", isn't three numbers (X.Y.Z).", printed)
                    self.assertEqual(printed.count("\n"), 1)  # one line: a version can't add a workflow command

    def test_a_version_that_is_already_released_fails_plainly_before_anything_is_built(self):
        step = self.step("check", "Fail if this version is already released")
        self.assertIn("env:\n          TAG: v${{ steps.version.outputs.version }}\n", step)
        # git ls-remote ends with 2 when the tag isn't there: any other failure stops the release too. It asks GitHub
        # by the repository's address, so the release job, which has no checkout, asks the same way.
        assert_in_order(self, step,
                        'git ls-remote --exit-code --tags "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY" "refs/tags/$TAG" '
                        '|| code=$?',
                        'if [ "$code" = 0 ]; then',
                        'echo "::error::$TAG is already released; bump the version in pyproject.toml"\n            exit 1\n',
                        'if [ "$code" != 2 ]; then',
                        'echo "::error::Couldn\'t ask GitHub whether $TAG is already released (git ls-remote ended with '
                        'code $code)."\n            exit 1\n')
        steps = re.split(r"\n      - ", self.jobs["check"])
        self.assertLess(steps.index(self.step("check", "The version to release")), steps.index(step))

    def test_the_release_job_checks_the_tag_again_just_before_it_makes_it(self):
        # so a release is never attached to a tag pushed by hand while the version was built
        check = self.step("check", "Fail if this version is already released")
        again = self.step("release", "Fail if this version is already released")
        script = re.compile(r"\n        run: \|[^\n]*\n(.*)", re.S)
        self.assertEqual(script.search(again)[1].rstrip(), script.search(check)[1].rstrip())  # word for word
        steps = re.split(r"\n      - ", self.jobs["release"])
        create = self.step("release", "Create the release and its tag, with the installer, the .deb and SHA256SUMS")
        self.assertEqual(steps.index(again) + 1, steps.index(create))

    def test_the_release_attaches_sha256sums_of_the_installer_and_the_deb_it_attaches(self):
        # sha256sum run in each file's folder, so each line has the bare name of the file as attached
        release = self.jobs["release"]
        made = release.index('(cd installer && sha256sum "mtg-sim-${TAG#v}-setup.exe") > SHA256SUMS\n')
        added = release.index('(cd deb && sha256sum "mtg-sim_${TAG#v}_amd64.deb") >> SHA256SUMS\n')
        self.assertLess(made, added)
        self.assertLess(added, release.index("gh release create"))
        self.assertEqual(re.findall(r">+ *SHA256SUMS", release), ["> SHA256SUMS", ">> SHA256SUMS"])  # nothing else writes it

    def test_the_release_makes_its_tag_at_the_pushed_commit_and_a_nightly_is_a_pre_release_never_the_latest(self):
        step = self.step("release", "Create the release and its tag, with the installer, the .deb and SHA256SUMS")
        assert_in_order(self, step, "nightly=()", 'if [ "$GITHUB_REF_NAME" = nightly ]; then',
                        "nightly=(--prerelease --latest=false)", "fi",
                        'gh release create "$TAG" --repo "$GITHUB_REPOSITORY" --target "$GITHUB_SHA" "${nightly[@]}" '
                        '--generate-notes --title "$TAG" "installer/mtg-sim-${TAG#v}-setup.exe" '
                        '"deb/mtg-sim_${TAG#v}_amd64.deb" SHA256SUMS\n')
        self.assertNotIn("--verify-tag", self.workflow)  # the tag is made with the release
        self.assertEqual(self.workflow.count("gh release create"), 1)

    def old_nightlies(self, *releases):
        """The tags the clean-up deletes, given gh release list's answer."""
        step = self.step("clean-up", "Keep the newest 10 nightlies, and delete the older ones with their tags")
        ended, printed, _ = run_python(step, "python3 - <<'EOF' > old-nightlies",
                                       {"releases.json": json.dumps(releases)}, {})
        self.assertEqual(ended, 0)
        return printed.splitlines()

    def test_only_the_newest_10_nightlies_by_version_are_kept(self):
        # as numbers: v0.1.0.10 is newer than v0.1.0.9, and every 0.1.1.N newer than every 0.1.0.N
        nightlies = [*(f"v0.1.0.{n}" for n in range(2, 12)), "v0.1.1.12", "v0.1.1.13"]
        listed = [{"tagName": tag, "isPrerelease": True} for tag in reversed(nightlies)]
        self.assertEqual(self.old_nightlies(*listed), ["v0.1.0.2", "v0.1.0.3"])
        self.assertEqual(self.old_nightlies(*listed[::-1]), ["v0.1.0.2", "v0.1.0.3"])  # whatever the list's order
        self.assertEqual(self.old_nightlies(*listed[:10]), [])
        self.assertEqual(self.old_nightlies(), [])

    def test_the_clean_up_never_deletes_a_release_or_a_pre_release_not_named_like_a_nightly(self):
        kept = [{"tagName": "v0.0.1", "isPrerelease": False}, {"tagName": "v0.0.1.1", "isPrerelease": False},
                {"tagName": "v0.0.2", "isPrerelease": True}, {"tagName": "v0.0.2.1.1", "isPrerelease": True},
                {"tagName": "nightly", "isPrerelease": True}, {"tagName": "v0.0.٣.1", "isPrerelease": True},
                {"tagName": "0.0.3.1", "isPrerelease": True}]
        nightlies = [{"tagName": f"v0.1.0.{n}", "isPrerelease": True} for n in range(1, 12)]
        self.assertEqual(self.old_nightlies(*kept, *nightlies), ["v0.1.0.1"])

    def test_the_clean_up_is_a_job_of_its_own_only_for_nightly_after_the_release_and_deletes_the_tags_too(self):
        job = self.jobs["clean-up"]
        self.assertTrue(job.startswith("    needs: release\n"), job)  # not after a release that failed
        self.assertIn("\n    if: github.ref_name == 'nightly'\n", job)
        step = self.step("clean-up", "Keep the newest 10 nightlies, and delete the older ones with their tags")
        assert_in_order(self, step, 'gh release list --repo "$GITHUB_REPOSITORY" --exclude-drafts --limit 1000 '
                                    "--json tagName,isPrerelease > releases.json\n",
                        "python3 - <<'EOF' > old-nightlies\n",
                        "while read -r tag <&3; do\n",  # from its own descriptor: no command in the loop can eat the list
                        'if gh release delete "$tag" --repo "$GITHUB_REPOSITORY" --cleanup-tag --yes; then\n',
                        "done 3< old-nightlies")
        self.assertEqual(self.workflow.count("gh release delete"), 1)
        self.assertNotIn("nightlies", self.jobs["release"])

    def test_a_nightly_that_is_already_deleted_is_skipped_and_any_other_failure_stops_the_clean_up(self):
        step = self.step("clean-up", "Keep the newest 10 nightlies, and delete the older ones with their tags")
        assert_in_order(self, step,
                        'if gh release delete "$tag" --repo "$GITHUB_REPOSITORY" --cleanup-tag --yes; then\n'
                        "              continue\n",
                        "listed=$(gh release list --repo \"$GITHUB_REPOSITORY\" --limit 1000 --json tagName --jq "
                        "'.[].tagName')\n",
                        'if grep -qxF "$tag" <<< "$listed"; then\n'
                        '              echo "::error::The nightly $tag couldn\'t be deleted."\n'
                        "              exit 1\n",
                        "refs=$(gh api \"repos/$GITHUB_REPOSITORY/git/matching-refs/tags/$tag\" --jq '.[].ref')\n",
                        'if grep -qxF "refs/tags/$tag" <<< "$refs"; then\n'
                        '              gh api --method DELETE "repos/$GITHUB_REPOSITORY/git/refs/tags/$tag"',
                        'echo "$tag was already deleted."\n')
        # A look-up that fails ends the step: its answer is assigned, where bash -e stops on the failure, and never
        # piped into grep, where the failure would read as "not there".
        self.assertNotRegex(step, r"\bgh [^\n]*\|")

    def test_only_the_release_and_clean_up_jobs_can_write(self):
        self.assertIn("\npermissions: {}\n", self.workflow)
        self.assertEqual(self.workflow.count("contents: write"), 2)
        self.assertEqual(self.workflow.count("permissions:"), 5)  # the top, and each job's own
        for name in "release", "clean-up":
            self.assertIn("\n    permissions:\n      contents: write\n", self.jobs[name], name)
            self.assertIn("\n    env:\n", self.jobs[name], name)
            self.assertIn("\n      GH_TOKEN: ${{ github.token }}\n", self.jobs[name], name)
        for name in "check", "build":
            self.assertIn("permissions:\n      contents: read\n", self.jobs[name], name)
        self.assertEqual(self.workflow.count("GH_TOKEN"), 2)

    def test_no_value_is_put_into_a_script_by_an_expression(self):
        for line in self.workflow.splitlines():
            if "${{" in line:  # only in env:, with:, outputs:, if: and the concurrency group
                self.assertRegex(line, r"^\s+(- )?[\w-]+: .*\$\{\{|^\s+if: ", line)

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

    def test_the_releases_section_describes_nightly_builds_and_releases_made_on_merge(self):
        releases = heading(self.readme, "Releases")
        for words in ("each merge into `nightly`", "`vX.Y.Z.N`", "run number", "never marked as the latest release",
                      "never commits it", "`0.1.0` < `0.1.0.7` < `0.1.1`", "newest 10", "deleted with their tags",
                      "Releases are never deleted", "each merge into `main`", "publishes nothing",
                      '"vX.Y.Z is already released; bump the version in pyproject.toml"', "The merge makes the release.",
                      "Every merge gets its own release", "published out of order", "still order by version"):
            self.assertIn(words, releases)
        for words in "one at a time", "keeps only the newest":
            self.assertNotIn(words, releases)  # no merge waits for another, so none loses its release
        self.assertIn('echo "::error::$TAG is already released; bump the version in pyproject.toml"',
                      read(".github/workflows/release.yml"))  # the message the README quotes
        for words in "git tag", "git push":
            self.assertNotIn(words, releases)  # the release makes its tag

    def test_the_ci_section_describes_what_runs_on_a_push_to_nightly_and_to_main(self):
        ci = heading(self.readme, "Continuous integration")
        for words in ("`.github/workflows/release.yml` runs on every push to `nightly` and to `main`", "`X.Y.Z.N`",
                      "already released", "for that run only", "newest 10", "one clean-up at a time",
                      "skipping any that is already deleted", "Only its release and clean-up jobs can write"):
            self.assertIn(words, ci)

    def test_the_update_section_covers_the_app_and_updating_by_hand(self):
        self.assertIn('CHECK_FOR_UPDATES = "Check for &updates..."', read("desktop/window.py"))  # in the Help menu
        update = heading(self.readme, "Update the app")
        for words in ("**Help > Check for updates**", "only when you click it", "never the API key", "`SHA256SUMS`",
                      "deleted and nothing runs", "a broken download", "asks, then starts the installer and closes",
                      "While Claude builds decks or a test runs, it doesn't start the installer",
                      "choose **Install and close** again", "without `ANTHROPIC_API_KEY`",
                      "`sudo apt install`", "never asks for admin rights", "By hand",
                      "[Install on Windows](#install-on-windows)", "[Install on Ubuntu](#install-on-ubuntu)",
                      "settings, matchups and `run/` folders stay", "not named `vX.Y.Z` or `vX.Y.Z.N`",
                      "**Get nightly builds**", "off by default", "nightly pre-releases included", "can have bugs",
                      "`mtg-sim-X.Y.Z.N-setup.exe`", "[Releases](#releases)"):
            self.assertIn(words, update)
        self.assertIn('"Get &nightly builds"', read("desktop/window.py"))  # in File > Settings
        for title in "Install on Windows", "Install on Ubuntu":
            self.assertIn("[Update the app](#update-the-app)", heading(self.readme, title), title)

    def test_the_app_folder_holds_pyproject_toml_for_the_version_and_the_self_test_reads_it(self):
        folder = heading(self.readme, "Build the app folder")
        self.assertIn("the fonts with their licenses, and `pyproject.toml` for the app's version", folder)
        self.assertIn("ends with code 0, or with 1 if the fonts didn't load, or if the app's version couldn't be read "
                      "from that `pyproject.toml` or isn't X.Y.Z, or a nightly build's X.Y.Z.N.", folder)


if __name__ == "__main__":
    unittest.main()

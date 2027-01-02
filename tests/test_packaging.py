"""The Windows installer (#83) and the Ubuntu package (#84): their checked-in files, the app's icon (#98), the workflows
that build and release them, and the README.

These read the checked-in files. build.yml's run on a pull request is what builds, installs and starts them."""
import contextlib
import io
import json
import os
import re
import runpy
import shutil
import struct
import subprocess
import sys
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
# release.yml's release job: its steps after SHA256SUMS
RESERVE = "Make the tag at this commit, unless an earlier try of this run made it"
PUBLISH = "Publish the release, with the installer, the .deb and SHA256SUMS"
LATEST = "Make the highest release the latest, whatever order runs end in"
CLEAN_UP = "Keep the newest 10 nightlies, and delete the older ones with their tags"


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


def github_release(id, tag, prerelease=True, draft=False, files=(), author="github-actions[bot]"):
    """A release as GitHub's REST API gives it, with only the fields release.yml reads. Its target, the commit it was
    built from, is sha(id)."""
    return {"id": id, "tag_name": tag, "draft": draft, "prerelease": prerelease, "target_commitish": sha(id),
            "author": {"login": author}, "assets": [{"name": name, "state": "uploaded"} for name in files]}


def sha(n):
    return f"{n:040x}"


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

    def test_every_push_gets_its_own_run(self):
        # A limit on runs at once would drop a waiting run, and with it a merge's release. Side by side, runs are safe:
        # each reserves its own tag, and a clean-up deletes a nightly's tag only while it's at the nightly's commit.
        self.assertNotIn("concurrency", self.workflow)

    def test_the_version_is_checked_then_built_and_install_checked_then_released(self):
        self.assertEqual(list(self.jobs), ["check", "build", "release"])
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

    def test_the_release_job_makes_its_tag_then_publishes_then_sets_the_latest_or_cleans_up(self):
        # ReleaseStepsInBashTest runs these steps; here, their order in the job
        names = ["Make SHA256SUMS of the installer and the .deb, for the app's Check for updates", RESERVE, PUBLISH, LATEST,
                 CLEAN_UP]
        steps = re.split(r"\n      - ", self.jobs["release"])
        self.assertEqual([steps.index(self.step("release", name)) for name in names],
                         list(range(len(steps) - len(names), len(steps))))
        self.assertEqual(self.workflow.count("git ls-remote --exit-code"), 1)  # the check job's, before anything is built

    def test_only_mains_own_step_makes_a_release_the_latest(self):
        # each release is published not as the latest, then main's step makes the highest one the latest: a run that
        # ends after a newer one's, or a re-run, can't make an older release the latest
        step = self.step("release", LATEST)
        self.assertTrue(step.startswith(f"name: {LATEST}\n        if: github.ref_name == 'main'\n"), step)
        self.assertIn('gh api --method PATCH "repos/$GITHUB_REPOSITORY/releases/$(< found)" -f make_latest=true', step)
        self.assertEqual(self.workflow.count("make_latest=true"), 1)
        self.assertEqual(self.workflow.count("make_latest"), 2)  # and the publish's make_latest=false
        self.assertNotIn("--latest", self.workflow)  # the check job's, before anything is built

    def test_the_release_attaches_sha256sums_of_the_installer_and_the_deb_it_attaches(self):
        # sha256sum run in each file's folder, so each line has the bare name of the file as attached
        release = self.jobs["release"]
        made = release.index('(cd installer && sha256sum "mtg-sim-${TAG#v}-setup.exe") > SHA256SUMS\n')
        added = release.index('(cd deb && sha256sum "mtg-sim_${TAG#v}_amd64.deb") >> SHA256SUMS\n')
        self.assertLess(made, added)
        self.assertLess(added, release.index("gh release create"))
        self.assertEqual(re.findall(r">+ *SHA256SUMS", release), ["> SHA256SUMS", ">> SHA256SUMS"])  # nothing else writes it

    def test_the_tag_is_made_by_a_call_that_fails_if_it_is_there_and_the_release_goes_on_that_tag(self):
        reserve, publish = self.step("release", RESERVE), self.step("release", PUBLISH)
        self.assertIn('gh api --method POST "repos/$GITHUB_REPOSITORY/git/refs" -f "ref=refs/tags/$TAG" '
                      '-f "sha=$GITHUB_SHA"', reserve)
        # --target records the build commit on the release, where the clean-up reads it; publishing never checks it
        assert_in_order(self, publish, "--prerelease", 'gh release create "$TAG" --repo "$GITHUB_REPOSITORY" --verify-tag '
                                       '--target "$GITHUB_SHA" --draft "${nightly[@]}" --generate-notes --title "$TAG" '
                                       '"installer/mtg-sim-${TAG#v}-setup.exe" "deb/mtg-sim_${TAG#v}_amd64.deb" SHA256SUMS\n',
                        'gh api --method PATCH "repos/$GITHUB_REPOSITORY/releases/$id" -F draft=false '
                        '-f make_latest=false')
        self.assertEqual(self.workflow.count("gh release create"), 1)
        self.assertEqual(self.workflow.count("--target"), 1)
        self.assertNotIn("target_commitish", publish)  # it would only apply to a tag gh made itself

    def old_nightlies(self, *releases):
        """The releases the clean-up picks to delete, as (ID, tag), given GitHub's list of releases."""
        ended, printed, _ = run_python(self.step("release", CLEAN_UP), "python3 - <<'EOF' > old-nightlies",
                                       {"releases.json": json.dumps(releases)}, {})
        self.assertEqual(ended, 0)
        return [tuple(line.split(" ")) for line in printed.splitlines()]

    def test_only_the_newest_10_nightlies_by_version_are_kept(self):
        # as numbers: v0.1.0.10 is newer than v0.1.0.9, and every 0.1.1.N newer than every 0.1.0.N
        tags = [*(f"v0.1.0.{n}" for n in range(2, 12)), "v0.1.1.12", "v0.1.1.13"]
        listed = [github_release(900 - n, tag) for n, tag in enumerate(tags)]  # the IDs don't follow the versions
        oldest = [("900", "v0.1.0.2", "published", sha(900)), ("899", "v0.1.0.3", "published", sha(899))]
        self.assertEqual(self.old_nightlies(*listed[::-1]), oldest)
        self.assertEqual(self.old_nightlies(*listed), oldest)  # whatever the list's order
        self.assertEqual(self.old_nightlies(*listed[:10]), [])
        self.assertEqual(self.old_nightlies(), [])
        # Drafts: an older one is picked, in case its tag was deleted by a clean-up that then failed (the clean-up
        # leaves it if its tag is there), and none counts as one of the 10
        underway, left = github_release(1, "v0.1.1.14", draft=True), github_release(2, "v0.1.0.1", draft=True)
        self.assertEqual(self.old_nightlies(underway, left, *listed), [("2", "v0.1.0.1", "draft", sha(2)), *oldest])
        self.assertEqual(self.old_nightlies(underway, left, *listed[:10]), [("2", "v0.1.0.1", "draft", sha(2))])
        self.assertEqual(self.old_nightlies(underway, left, *listed[:9]), [])

    def test_a_nightlys_commit_is_the_one_its_release_records_as_a_full_sha(self):
        # never its tag's: a tag moved between two runs of the clean-up would then look as listed
        nightlies = [github_release(100 + n, f"v0.1.0.{n}") for n in range(1, 12)]
        for target in "nightly", "ABCDEF" + "0" * 34, sha(101)[:-1], sha(101) + "0", f"{sha(101)}\n", "", None:
            with self.subTest(target=target):
                oldest = {**nightlies[0], "target_commitish": target}
                self.assertEqual(self.old_nightlies(oldest, *nightlies[1:]), [("101", "v0.1.0.1", "published", "unknown")])

    def test_the_clean_up_never_picks_a_release_or_a_pre_release_not_named_like_a_nightly_or_not_made_by_the_workflow(self):
        kept = [github_release(1, "v0.0.1", prerelease=False), github_release(2, "v0.0.1.1", prerelease=False),
                github_release(3, "v0.0.2"), github_release(4, "v0.0.2.1.1"), github_release(5, "nightly"),
                github_release(6, "v0.0.٣.1"), github_release(7, "0.0.3.1"), github_release(8, "v0.0.0.1", author="someone"),
                github_release(9, "v0.0.0.2", draft=True, author="someone")]
        nightlies = [github_release(100 + n, f"v0.1.0.{n}") for n in range(1, 12)]
        self.assertEqual(self.old_nightlies(*kept, *nightlies), [("101", "v0.1.0.1", "published", sha(101))])

    def test_the_clean_up_is_the_release_jobs_last_step_only_for_nightly_and_deletes_by_id(self):
        # ReleaseStepsInBashTest runs it; here, that it runs only after the nightly is published
        step = self.step("release", CLEAN_UP)
        self.assertTrue(self.jobs["release"].endswith(step), step)
        self.assertTrue(step.startswith(f"name: {CLEAN_UP}\n        if: github.ref_name == 'nightly'\n"), step)
        assert_in_order(self, step, 'gh api "repos/$GITHUB_REPOSITORY/releases?per_page=100" > releases.json\n',
                        "python3 - <<'EOF' > old-nightlies\n",
                        "done 3< old-nightlies")
        self.assertNotIn("gh release delete", self.workflow)  # by tag name: it could delete what replaced the nightly
        self.assertNotIn("nightlies", self.step("release", PUBLISH))

    def test_no_answer_from_gh_is_piped_where_its_failure_would_be_lost(self):
        # A failed look-up ends its step: its answer is assigned or kept in a file, never piped into another command,
        # where bash would read the failure as an answer.
        self.assertNotRegex(self.jobs["release"], r"\bgh [^\n]*(?<!\|)\|(?!\|)")  # || is fine: it reads the failure

    def test_only_the_release_job_can_write(self):
        self.assertIn("\npermissions: {}\n", self.workflow)
        self.assertEqual(self.workflow.count("contents: write"), 1)
        self.assertEqual(self.workflow.count("permissions:"), 4)  # the top, and each job's own
        self.assertIn("\n    permissions:\n      contents: write\n", self.jobs["release"])
        self.assertIn("\n    env:\n      TAG: v${{ needs.check.outputs.version }}\n      GH_TOKEN: ${{ github.token }}\n",
                      self.jobs["release"])
        for name in "check", "build":
            self.assertIn("permissions:\n      contents: read\n", self.jobs[name], name)
        self.assertEqual(self.workflow.count("GH_TOKEN"), 1)

    def test_no_value_is_put_into_a_script_by_an_expression(self):
        for line in self.workflow.splitlines():
            if "${{" in line:  # only in env:, with:, outputs: and if:
                self.assertRegex(line, r"^\s+(- )?[\w-]+: .*\$\{\{|^\s+if: ", line)

    def test_every_action_is_pinned(self):
        assert_actions_pinned(self, self.workflow)


# A stand-in for gh or git in ReleaseStepsInBashTest: it logs its call, then gives the answer the test set for it.
STANDIN = '''\
import json, os, sys
call = sys.argv[1:]  # the program's name, then its arguments
with open(os.environ["STANDIN_LOG"], "a", encoding="utf-8") as log:
    print(json.dumps(call), file=log)
with open(os.environ["STANDIN_ANSWERS"], encoding="utf-8") as file:
    answers = json.load(file)
for at, (asked, ended, printed) in enumerate(answers):
    if asked == call:
        del answers[at]  # each answer is given once: the same call asked again gets the next one
        with open(os.environ["STANDIN_ANSWERS"], "w", encoding="utf-8") as file:
            json.dump(answers, file)
        sys.stdout.buffer.write(printed.encode())
        sys.exit(ended)
print(f"stand-in: no answer for {call}", file=sys.stderr)
sys.exit(97)
'''
# Run before each step: it stops there unless gh and git are the stand-ins.
SEALED = """\
standins=$(cd "$STANDINS" && pwd)
if [ "$(command -v gh)" != "$standins/gh" ] || [ "$(command -v git)" != "$standins/git" ]; then
  echo "gh is $(command -v gh) and git is $(command -v git), not the stand-ins in $standins"
  exit 98
fi
"""
MOVED = "::error::The tag {tag} isn't at the commit its nightly was built from, so it isn't deleted.\n"


class ReleaseStepsInBashTest(unittest.TestCase):
    """release.yml's release job: its steps after SHA256SUMS, run under bash as GitHub runs them, with stand-in gh and
    git programs that log each call and answer it as GitHub would. Nothing here reaches the real gh, git or GitHub: the
    steps' PATH has only the stand-ins and a python3, HOME and gh's config are empty folders, the token isn't one, and
    each step starts only once gh and git are the stand-ins."""

    REPO, SHA, OTHER = "example/mtg_sim", "a" * 40, "b" * 40

    @classmethod
    def setUpClass(cls):
        cls.release = jobs(read(".github/workflows/release.yml"))["release"]
        cls.shell = shutil.which("bash")
        if not cls.shell:
            raise unittest.SkipTest("there's no bash to run release.yml's steps with")
        if os.name == "nt" and not all((Path(cls.shell).parent / name).exists() for name in ("msys-2.0.dll", "tr.exe")):
            raise unittest.SkipTest(f"{cls.shell} isn't Git for Windows' usr\\bin\\bash, which takes a Windows PATH "
                                    "and has tr beside it")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        for name in "standins", "tools", "home", "gh-config", "work":
            (self.root / name).mkdir()
        self.write("standin.py", STANDIN)
        python, standin = Path(sys.executable).as_posix(), (self.root / "standin.py").as_posix()
        for name in "gh", "git":
            self.write(f"standins/{name}", f'#!/bin/sh\nexec "{python}" "{standin}" {name} "$@"\n', program=True)
        if os.name == "nt":  # Python on Windows ends its lines with \r\n, and the runner's doesn't
            self.write("tools/python3", f'#!/bin/bash\nset -o pipefail\n"{python}" "$@" | /usr/bin/tr -d "\\r"\n',
                       program=True)
        else:
            self.write("tools/python3", f'#!/bin/sh\nexec "{python}" "$@"\n', program=True)
        ended, printed = self.run_bash('command -v gh git python3\ncd "$STANDINS" && pwd\n', "nightly", "v0.2.0.7")
        self.assertEqual(ended, 0, printed)
        gh, git, python3, standins = printed.splitlines()
        self.assertEqual((gh, git), (f"{standins}/gh", f"{standins}/git"))  # or nothing here runs
        self.assertTrue(python3.endswith("/tools/python3"), python3)

    def write(self, name, text, program=False):
        path = self.root / name
        path.write_text(text, encoding="utf-8", newline="\n")
        if program:
            path.chmod(0o755)

    def run_bash(self, script, branch, tag):
        """Runs script as GitHub runs a step's, in the sealed environment: its exit code, and what it printed."""
        self.write("step.sh", script)
        env = {"PATH": os.pathsep.join(str(self.root / name) for name in ("standins", "tools")),
               "HOME": str(self.root / "home"), "GH_CONFIG_DIR": str(self.root / "gh-config"),  # and no GH_HOST
               "GH_TOKEN": "not-a-token", "GITHUB_TOKEN": "not-a-token", "GITHUB_ACTIONS": "true",
               "GITHUB_REPOSITORY": self.REPO, "GITHUB_SHA": self.SHA, "GITHUB_REF": f"refs/heads/{branch}",
               "GITHUB_REF_NAME": branch, "GITHUB_SERVER_URL": "https://github.invalid", "GITHUB_RUN_NUMBER": "7",
               "TAG": tag,  # the release job's
               "STANDINS": (self.root / "standins").as_posix(), "STANDIN_LOG": str(self.root / "calls"),
               "STANDIN_ANSWERS": str(self.root / "answers.json"), "TMP": str(self.root), "TEMP": str(self.root),
               "MSYS_NO_PATHCONV": "1", "MSYS2_ARG_CONV_EXCL": "*"}  # Git Bash: arguments reach Python as they are
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]  # Python on Windows needs it to start
        done = subprocess.run([self.shell, "--noprofile", "--norc", "-eo", "pipefail", (self.root / "step.sh").as_posix()],
                              cwd=self.root / "work", env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace")

    def run_steps(self, branch, tag, answers, *names):
        """Runs the release job's steps by name, each in a bash of its own as GitHub does, until one fails. Returns the
        last one's exit code, what they printed, and the stand-ins' calls, each [program, *arguments]."""
        self.write("answers.json", json.dumps(answers))
        self.write("calls", "")
        printed = ""
        for name in names:
            run = re.search(r"\n +run: \|[^\n]*\n(.*)", step_of(self.release, name), re.S)[1]
            ended, out = self.run_bash(SEALED + textwrap.dedent(run), branch, tag)
            printed += out
            self.assertNotEqual(ended, 98, out)  # gh or git wasn't the stand-in, so the step didn't start
            if ended:
                break
        calls = [json.loads(line) for line in (self.root / "calls").read_text(encoding="utf-8").splitlines()]
        return ended, printed, calls

    # The stand-ins' answers, each [call, exit code, what it prints]

    def gh(self, *args, ended=0, printed=""):
        return [["gh", *args], ended, printed]

    def get(self, path, status, body=None):
        """gh api --include's answer to path: the HTTP status line, a header and a blank line, then the JSON."""
        reason = {200: "OK", 404: "Not Found", 500: "Internal Server Error"}[status]
        body = json.dumps({"message": reason} if body is None else body)
        return self.gh("api", "--include", f"repos/{self.REPO}/{path}", ended=int(status != 200),
                       printed=f"HTTP/2.0 {status} {reason}\nContent-Type: application/json; charset=utf-8\r\n\r\n{body}")

    def unanswered(self, path):  # gh couldn't reach GitHub
        return self.gh("api", "--include", f"repos/{self.REPO}/{path}", ended=1)

    def ref(self, tag, at):
        return self.get(f"git/ref/tags/{tag}", 200, {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": at}})

    def listing(self, *releases, ended=0):
        return self.gh("api", f"repos/{self.REPO}/releases?per_page=100", ended=ended,
                       printed="" if ended else json.dumps(releases))

    def tag_at(self, tag, at, ended=0):
        return self.gh("api", f"repos/{self.REPO}/git/ref/tags/{tag}", "--jq", '.object.type + " " + .object.sha',
                       ended=ended, printed="" if ended else f"commit {at}\n")

    def make_tag(self, tag, ended=0):
        return self.gh("api", "--method", "POST", f"repos/{self.REPO}/git/refs", "-f", f"ref=refs/tags/{tag}",
                       "-f", f"sha={self.SHA}", ended=ended, printed="" if ended else "{}")

    def create(self, tag, ended=0):
        nightly = ["--prerelease"] if tag.count(".") == 3 else []
        exe, deb, sums = self.files(tag)
        return self.gh("release", "create", tag, "--repo", self.REPO, "--verify-tag", "--target", self.SHA, "--draft",
                       *nightly, "--generate-notes", "--title", tag, f"installer/{exe}", f"deb/{deb}", sums, ended=ended)

    def publish(self, id):
        return self.gh("api", "--method", "PATCH", f"repos/{self.REPO}/releases/{id}", "-F", "draft=false",
                       "-f", "make_latest=false")

    def make_latest(self, id):
        return self.gh("api", "--method", "PATCH", f"repos/{self.REPO}/releases/{id}", "-f", "make_latest=true")

    def latest_is(self, release):
        """GitHub's answer to which release is the latest: release, or None for none yet."""
        return self.get("releases/latest", 404) if release is None else self.get("releases/latest", 200, release)

    def delete(self, path, ended=0):
        return self.gh("api", "--method", "DELETE", f"repos/{self.REPO}/{path}", ended=ended)

    @staticmethod
    def files(tag):
        return f"mtg-sim-{tag[1:]}-setup.exe", f"mtg-sim_{tag[1:]}_amd64.deb", "SHA256SUMS"

    def draft(self, id, tag, **fields):
        """This workflow's draft of a release, with all of its files."""
        return github_release(id, tag, prerelease=tag.count(".") == 3, draft=True, files=self.files(tag), **fields)

    def nightlies(self, count):
        """v0.1.0.1 to v0.1.0.<count>, with the IDs 201 on."""
        return [github_release(200 + n, f"v0.1.0.{n}") for n in range(1, count + 1)]

    def cleaned(self, nightly):
        """The clean-up's calls for a nightly it deletes, once it has listed its tag at sha(ID): its tag first, so a
        re-run still finds a release whose own delete failed."""
        id, tag = nightly["id"], nightly["tag_name"]
        return [self.get(f"releases/{id}", 200, nightly), self.ref(tag, sha(id)), self.delete(f"git/refs/tags/{tag}"),
                self.delete(f"releases/{id}")]

    @staticmethod
    def asked(answers):
        return [call for call, _, _ in answers]

    @staticmethod
    def writes(calls):
        return [call for call in calls if "--method" in call or call[:2] == ["gh", "release"]]

    def deletes(self, calls):
        return [call[4].removeprefix(f"repos/{self.REPO}/") for call in calls if call[2:4] == ["--method", "DELETE"]]

    # Publishing

    def test_a_nightly_makes_its_tag_publishes_its_draft_then_keeps_the_newest_10(self):
        tag = "v0.2.0.7"
        older = [github_release(40 + n, f"v0.2.0.{n}") for n in range(1, 7)]
        answers = [self.make_tag(tag), self.listing(*older), self.create(tag), self.listing(self.draft(55, tag), *older),
                   self.tag_at(tag, self.SHA), self.publish(55),
                   self.listing(github_release(55, tag, files=self.files(tag)), *older)]  # 7 nightlies: none deleted
        ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertEqual(calls, self.asked(answers))

    def test_main_makes_its_tag_publishes_its_draft_then_makes_it_the_latest_release(self):
        tag = "v0.2.0"
        old, mine = github_release(30, "v0.1.0", prerelease=False), github_release(60, tag, prerelease=False)
        published = [self.make_tag(tag), self.listing(old), self.create(tag), self.listing(self.draft(60, tag), old),
                     self.tag_at(tag, self.SHA), self.publish(60)]  # not as the latest, whatever the order runs end in
        with self.subTest("after another release"):
            answers = [*published, self.listing(mine, old), self.latest_is(old), self.make_latest(60),
                       self.listing(mine, old), self.latest_is(mine)]
            ended, printed, calls = self.run_steps("main", tag, answers, RESERVE, PUBLISH, LATEST)
            self.assertEqual(ended, 0, printed)
            self.assertEqual(calls, self.asked(answers))
        with self.subTest("as the first release"):
            answers = [*published, self.listing(mine), self.latest_is(None), self.make_latest(60), self.listing(mine),
                       self.latest_is(mine)]
            ended, printed, calls = self.run_steps("main", tag, answers, RESERVE, PUBLISH, LATEST)
            self.assertEqual(ended, 0, printed)
            self.assertEqual(calls, self.asked(answers))

    def test_an_older_release_published_after_a_newer_one_never_becomes_the_latest(self):
        tag = "v0.2.0"
        mine, newer = github_release(60, tag, prerelease=False), github_release(70, "v0.2.1", prerelease=False)
        # a re-run, after v0.2.1 was published
        answers = [self.make_tag(tag, ended=1), self.tag_at(tag, self.SHA), self.listing(newer), self.create(tag),
                   self.listing(self.draft(60, tag), newer), self.tag_at(tag, self.SHA), self.publish(60),
                   self.listing(mine, newer), self.latest_is(newer)]
        ended, printed, calls = self.run_steps("main", tag, answers, RESERVE, PUBLISH, LATEST)
        self.assertEqual(ended, 0, printed)
        self.assertEqual(calls, self.asked(answers))
        self.assertFalse([call for call in calls if "make_latest=true" in call])

    def test_a_run_that_overlaps_another_leaves_the_highest_release_the_latest(self):
        old, mine = github_release(30, "v0.1.0", prerelease=False), github_release(60, "v0.2.0", prerelease=False)
        newer = github_release(70, "v0.2.1", prerelease=False)
        with self.subTest("seen only on the second look"):  # published after this run's first look
            answers = [self.listing(mine, old), self.latest_is(old), self.make_latest(60),
                       self.listing(newer, mine, old), self.latest_is(mine), self.make_latest(70),
                       self.listing(newer, mine, old), self.latest_is(newer)]
            ended, printed, calls = self.run_steps("main", "v0.2.0", answers, LATEST)
            self.assertEqual(ended, 0, printed)
            self.assertEqual(calls, self.asked(answers))
        with self.subTest("never settling"):
            answers = [*[self.listing(mine, old), self.latest_is(old), self.make_latest(60)] * 3, self.listing(mine, old),
                       self.latest_is(old)]
            ended, printed, calls = self.run_steps("main", "v0.2.0", answers, LATEST)
            self.assertEqual(ended, 1)
            self.assertIn("::error::The latest release still isn't the highest one after 3 changes, so this step stops.\n",
                          printed)
            self.assertEqual(calls, self.asked(answers))

    def test_a_look_up_that_fails_leaves_the_latest_release_as_it_is(self):
        mine = github_release(60, "v0.2.0", prerelease=False)
        cases = {"the list of releases": [self.listing(ended=1)],
                 "a list that isn't one": [self.gh("api", f"repos/{self.REPO}/releases?per_page=100",
                                                   printed='{"message": "Moved"}'), self.latest_is(mine)],
                 "the latest release": [self.listing(mine), self.get("releases/latest", 500)],
                 "no answer at all": [self.listing(mine), self.unanswered("releases/latest")],
                 "no release to make the latest": [self.listing(), self.latest_is(None)]}
        for what, answers in cases.items():
            with self.subTest(what):
                ended, printed, calls = self.run_steps("main", "v0.2.0", answers, LATEST)
                self.assertEqual(ended, 1, printed)
                self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))
                if what != "the list of releases":  # gh says why itself
                    self.assertIn("::error::", printed)

    def test_a_tag_another_commit_takes_after_the_check_gets_nothing_published_under_it(self):
        tag = "v0.2.0.7"
        with self.subTest("before the release job makes it"):
            answers = [self.make_tag(tag, ended=1), self.tag_at(tag, self.OTHER)]
            ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH)
            self.assertEqual(ended, 1)
            self.assertIn(f"::error::{tag} is already released; bump the version in pyproject.toml\n", printed)
            self.assertEqual(calls, self.asked(answers))
        with self.subTest("while its draft is made"):
            answers = [self.listing(), self.create(tag), self.listing(self.draft(55, tag)), self.tag_at(tag, self.OTHER)]
            ended, printed, calls = self.run_steps("nightly", tag, answers, PUBLISH)
            self.assertEqual(ended, 1)
            self.assertIn(f"::error::The tag {tag} isn't at this commit any more, so its release stays a draft.\n",
                          printed)
            self.assertEqual(calls, self.asked(answers))  # never made public
        with self.subTest("where GitHub doesn't say"):
            answers = [self.make_tag(tag, ended=1), self.tag_at(tag, self.SHA, ended=1)]
            ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH)
            self.assertEqual(ended, 1)
            self.assertIn(f"::error::Couldn't make the tag {tag}, or find out where it is.\n", printed)
            self.assertEqual(calls, self.asked(answers))

    def test_a_failed_upload_publishes_nothing_and_a_re_run_goes_on_from_the_tag(self):
        tag = "v0.2.0.7"
        exe, deb, sums = self.files(tag)
        answers = [self.make_tag(tag), self.listing(), self.create(tag, ended=1)]
        ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH, CLEAN_UP)
        self.assertEqual(ended, 1)
        self.assertEqual(calls, self.asked(answers))  # its draft never made public

        leftover = github_release(41, tag, draft=True, files=(exe,))
        leftover["assets"].append({"name": deb, "state": "starter"})  # never uploaded
        published = github_release(42, tag, files=(exe, deb, sums))
        answers = [self.make_tag(tag, ended=1), self.tag_at(tag, self.SHA), self.listing(leftover),
                   self.delete("releases/41"), self.create(tag), self.listing(self.draft(42, tag)),
                   self.tag_at(tag, self.SHA), self.publish(42), self.listing(published)]
        ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertIn(f"{tag} is at this commit already, from an earlier try of this run: going on from there.", printed)
        self.assertEqual(calls, self.asked(answers))

        # once it's published, as when only the clean-up failed: nothing is published again
        answers = [self.make_tag(tag, ended=1), self.tag_at(tag, self.SHA), self.listing(published),
                   self.listing(published)]
        ended, printed, calls = self.run_steps("nightly", tag, answers, RESERVE, PUBLISH, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertIn(f"{tag} is published already, by an earlier try of this run.", printed)
        self.assertEqual(calls, self.asked(answers))

    def test_publishing_stops_at_a_draft_it_did_not_make_or_a_release_missing_a_file(self):
        tag = "v0.2.0.7"
        short = self.draft(55, tag)
        del short["assets"][1]
        cases = {"someone's draft of this release": [self.listing(self.draft(41, tag, author="someone"))],
                 "its new draft missing a file": [self.listing(), self.create(tag), self.listing(short)],
                 "this release published missing a file": [self.listing({**short, "draft": False})]}
        for what, answers in cases.items():
            with self.subTest(what):
                ended, printed, calls = self.run_steps("nightly", tag, answers, PUBLISH)
                self.assertEqual(ended, 1)
                self.assertIn("::error::", printed)
                self.assertEqual(calls, self.asked(answers))  # nothing deleted or made public

    # Cleaning up

    def test_the_clean_up_deletes_the_3_oldest_of_13_nightlies_by_id_with_their_tags(self):
        nightlies = self.nightlies(13)
        answers = [self.listing(*nightlies[::-1], github_release(150, "v0.1.0", prerelease=False),
                                self.draft(300, "v0.1.1.1"))]
        for nightly in nightlies[:3]:
            answers += self.cleaned(nightly)
        ended, printed, calls = self.run_steps("nightly", "v0.1.0.13", answers, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertEqual(calls, self.asked(answers))
        self.assertEqual(self.deletes(calls), [path for n in (1, 2, 3)
                                               for path in (f"git/refs/tags/v0.1.0.{n}", f"releases/20{n}")])

    def test_a_nightly_changed_since_the_listing_is_not_deleted(self):
        nightlies = self.nightlies(11)
        listed = [self.listing(*nightlies)]
        changes = {"made a release": {"prerelease": False}, "moved to another tag": {"tag_name": "v0.1.0.1-old"},
                   "moved to another commit": {"target_commitish": self.OTHER}, "made by someone": {"author": {"login": "someone"}}}
        for what, change in changes.items():
            with self.subTest(what):
                answers = [*listed, self.get("releases/201", 200, {**nightlies[0], **change})]
                ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
                self.assertEqual(ended, 1)
                self.assertIn("::error::The nightly v0.1.0.1 changed after it was listed, so it isn't deleted.\n",
                              printed)
                self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))
        with self.subTest("made a draft with its tag still there"):
            answers = [*listed, self.get("releases/201", 200, {**nightlies[0], "draft": True}), self.ref("v0.1.0.1", sha(201))]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn("::error::The nightly v0.1.0.1 was made a draft with its tag still there, so it isn't deleted.\n",
                          printed)
            self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))
        with self.subTest("its tag moved"):
            answers = [*listed, self.get("releases/201", 200, nightlies[0]), self.ref("v0.1.0.1", self.OTHER)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn(MOVED.format(tag="v0.1.0.1"), printed)
            self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))

    def test_a_nightly_whose_release_does_not_record_a_full_commit_sha_is_not_deleted(self):
        nightlies = self.nightlies(11)
        answers = [self.listing({**nightlies[0], "target_commitish": "nightly"}, *nightlies[1:])]
        ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
        self.assertEqual(ended, 1)
        self.assertIn("::error::The nightly v0.1.0.1 doesn't record the commit it was built from, so it isn't deleted.\n",
                      printed)
        self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))

    def test_a_nightly_already_deleted_is_skipped_and_its_tag_never_deleted_without_it(self):
        answers = [self.listing(*self.nightlies(11)), self.get("releases/201", 404)]
        ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))
        self.assertIn("The nightly v0.1.0.1 is already deleted.", printed)

    def test_a_re_run_finishes_a_clean_up_that_failed_partway(self):
        nightlies, oldest = self.nightlies(11), self.nightlies(1)[0]
        with self.subTest("its tag deleted and its release not"):
            answers = [self.listing(*nightlies), self.get("releases/201", 200, oldest), self.ref("v0.1.0.1", sha(201)),
                       self.delete("git/refs/tags/v0.1.0.1"), self.delete("releases/201", ended=1),
                       self.get("releases/201", 200, oldest)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertEqual(calls, self.asked(answers))
            # its re-run lists 10 other nightlies and that one, without its tag: published still, or made a draft
            for left, looked in (oldest, []), ({**oldest, "draft": True}, [self.get("git/ref/tags/v0.1.0.1", 404)]):
                with self.subTest(draft=left["draft"]):
                    answers = [self.listing(*nightlies[1:], left), *looked, self.get("releases/201", 200, left),
                               self.get("git/ref/tags/v0.1.0.1", 404), self.delete("releases/201")]
                    ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
                    self.assertEqual(ended, 0, printed)
                    self.assertEqual(calls, self.asked(answers))
                    self.assertEqual(self.deletes(calls), ["releases/201"])  # by ID, and no tag deleted
        with self.subTest("its tag not deleted"):
            answers = [self.listing(*nightlies), self.get("releases/201", 200, oldest), self.ref("v0.1.0.1", sha(201)),
                       self.delete("git/refs/tags/v0.1.0.1", ended=1), self.ref("v0.1.0.1", sha(201))]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn("::error::A delete failed, and what it deletes is still there.\n", printed)
            self.assertEqual(calls, self.asked(answers))  # nothing changed: the re-run deletes both
            answers = [self.listing(*nightlies), *self.cleaned(oldest)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 0, printed)
            self.assertEqual(self.deletes(calls), ["git/refs/tags/v0.1.0.1", "releases/201"])
        with self.subTest("its tag not deleted, then moved before the re-run"):
            # the nightly's release stays as it was: only its own record of the commit shows the tag moved
            answers = [self.listing(*nightlies), self.get("releases/201", 200, oldest), self.ref("v0.1.0.1", sha(201)),
                       self.delete("git/refs/tags/v0.1.0.1", ended=1), self.ref("v0.1.0.1", sha(201))]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertEqual(calls, self.asked(answers))
            answers = [self.listing(*nightlies), self.get("releases/201", 200, oldest), self.ref("v0.1.0.1", self.OTHER)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn(MOVED.format(tag="v0.1.0.1"), printed)
            self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))  # its only read of the tag: at B
        with self.subTest("its tag moved while the re-run deletes it"):
            answers = [self.listing(*nightlies), self.get("releases/201", 200, oldest), self.ref("v0.1.0.1", self.OTHER)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn(MOVED.format(tag="v0.1.0.1"), printed)
            self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))

    def test_a_nightlys_draft_with_its_tag_is_left_alone(self):
        nightlies = self.nightlies(11)
        underway = self.draft(300, "v0.1.0.12")  # its tag made first: the newest, so never picked
        stuck = github_release(150, "v0.1.0.0", draft=True)  # old, but its tag is there: a publish that never finished
        answers = [self.listing(underway, *nightlies, stuck), self.ref("v0.1.0.0", sha(150)), *self.cleaned(nightlies[0])]
        ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
        self.assertEqual(ended, 0, printed)
        self.assertEqual(calls, self.asked(answers))
        self.assertEqual(self.deletes(calls), ["git/refs/tags/v0.1.0.1", "releases/201"])

    def test_a_nightlys_draft_that_gets_its_tag_back_after_the_listing_is_left_alone(self):
        # listed without its tag, as a clean-up that failed would leave it, then its tag made again, as by a re-run
        # of its publish: a publish not finished, whatever commit the tag is at
        nightlies = self.nightlies(12)
        draft = {**nightlies[0], "draft": True}
        for at in sha(201), self.OTHER:
            with self.subTest(at=at):
                answers = [self.listing(draft, *nightlies[1:]), self.get("git/ref/tags/v0.1.0.1", 404),
                           self.get("releases/201", 200, draft), self.ref("v0.1.0.1", at), *self.cleaned(nightlies[1])]
                ended, printed, calls = self.run_steps("nightly", "v0.1.0.12", answers, CLEAN_UP)
                self.assertEqual(ended, 0, printed)
                self.assertIn("The nightly v0.1.0.1 is a draft with its tag again, a publish not finished: left alone.",
                              printed)
                self.assertEqual(calls, self.asked(answers))
                self.assertEqual(self.deletes(calls), ["git/refs/tags/v0.1.0.2", "releases/202"])  # the next one only

    def test_a_delete_that_fails_is_fine_only_if_another_runs_clean_up_deleted_it_first(self):
        nightly = self.nightlies(11)[0]
        listed = [self.listing(*self.nightlies(11)), self.get("releases/201", 200, nightly), self.ref("v0.1.0.1", sha(201)),
                  self.delete("git/refs/tags/v0.1.0.1", ended=1)]
        with self.subTest("deleted by the other run"):
            answers = [*listed, self.get("git/ref/tags/v0.1.0.1", 404), self.delete("releases/201", ended=1),
                       self.get("releases/201", 404)]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 0, printed)
            self.assertEqual(calls, self.asked(answers))
        with self.subTest("still there"):
            answers = [*listed, self.ref("v0.1.0.1", sha(201))]
            ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
            self.assertEqual(ended, 1)
            self.assertIn("::error::A delete failed, and what it deletes is still there.\n", printed)
            self.assertEqual(calls, self.asked(answers))

    def test_a_look_up_that_fails_stops_the_clean_up_before_it_deletes_anything(self):
        nightlies = self.nightlies(11)
        listing = self.listing(*nightlies)
        cases = {"the list of releases": [self.listing(ended=1)],
                 "a draft's tag, as it's listed": [self.listing({**nightlies[0], "draft": True}, *nightlies[1:]),
                                                   self.get("git/ref/tags/v0.1.0.1", 500)],
                 "the nightly": [listing, self.unanswered("releases/201")],
                 "the tag, before it's deleted": [listing, self.get("releases/201", 200, nightlies[0]),
                                                  self.unanswered("git/ref/tags/v0.1.0.1")]}
        for what, answers in cases.items():
            with self.subTest(what):
                ended, printed, calls = self.run_steps("nightly", "v0.1.0.11", answers, CLEAN_UP)
                self.assertEqual(ended, 1, printed)
                self.assertEqual((calls, self.writes(calls)), (self.asked(answers), []))  # and nothing asked after it
                if what != "the list of releases":  # gh says why itself
                    self.assertIn("::error::GitHub didn't answer a look-up", printed)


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

    def test_the_settings_say_that_cancel_leaves_a_saved_or_removed_key(self):
        [sentence] = [s for s in heading(self.readme, "Desktop app").split(". ") if "**OK** saves all of them" in s]
        for words in ("**Cancel** discards the changes not yet saved with **OK**",
                      "**Save key** and **Remove key** act at once"):  # as the Settings dialog does
            self.assertIn(words, sentence)

    def test_java_memory_is_a_jars_limit_that_forge_exe_doesnt_get(self):
        # sealed_sim.forge_command gives -Xmx only to a jar, so no line may say how much memory each Forge uses
        lines = self.readme.splitlines()
        for start in "- **Tests**:", "| `--workers` |", "| `--java-mem` |":
            [line] = [line for line in lines if line.startswith(start)]
            self.assertNotIn("uses about", line)
            for words in "may use", "`-Xmx`", "`forge.exe` doesn't get":
                self.assertIn(words, line)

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
                      "Every merge gets its own release", "published out of order", "still order by version",
                      "`0.1.1` < `0.1.1.8`", "doesn't downgrade the app", "a release with a higher X.Y.Z",
                      "The highest release by version is the latest", "even when an older one is published after it"):
            self.assertIn(words, releases)
        for words in "one at a time", "keeps only the newest", "newer than every nightly":
            self.assertNotIn(words, releases)  # no merge waits for another; a nightly after the bump is newer
        self.assertIn('echo "::error::$TAG is already released; bump the version in pyproject.toml"',
                      read(".github/workflows/release.yml"))  # the message the README quotes
        for words in "git tag", "git push":
            self.assertNotIn(words, releases)  # the release makes its tag

    def test_the_ci_section_describes_what_runs_on_a_push_to_nightly_and_to_main(self):
        ci = heading(self.readme, "Continuous integration")
        for words in ("`.github/workflows/release.yml` runs on every push to `nightly` and to `main`", "`X.Y.Z.N`",
                      "already released", "for that run only", "with a call that fails if the tag is there",
                      "only once every file is uploaded and the tag is still at that commit", "newest 10", "by their IDs",
                      "its tag only while it's at the commit the nightly was built from, as its release records it", "The release job is the only one that can write",
                      "re-run its failed jobs", "goes on from there", "never public with a file missing",
                      "**Re-run all jobs** stops at the first check", "never as the latest",
                      "makes the highest release by version the latest", "looks again after each change",
                      "each after its tag", "never deletes a tag without its nightly",
                      "A re-run finds a nightly whose tag was deleted",
                      "leaves alone a nightly's draft that still has its tag or gets it back"):
            self.assertIn(words, ci)
        for words in "one at a time", "clean-up job", "clean-up at a time":
            self.assertNotIn(words, ci)  # the clean-up is the release job's last step, and no run waits for another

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
                      "`mtg-sim-X.Y.Z.N-setup.exe`", "[Releases](#releases)", "doesn't downgrade the app",
                      "a release with a higher X.Y.Z"):
            self.assertIn(words, update)
        self.assertNotIn("newer than every nightly", update)  # a nightly built after the bump is newer than its release
        self.assertIn('"Get &nightly builds"', read("desktop/window.py"))  # in File > Settings
        for title in "Install on Windows", "Install on Ubuntu":
            self.assertIn("[Update the app](#update-the-app)", heading(self.readme, title), title)

    def test_the_app_folder_holds_pyproject_toml_for_the_version_and_the_self_test_reads_it(self):
        folder = heading(self.readme, "Build the app folder")
        self.assertIn("the fonts with their licenses, the app's icon (`desktop/mtg-sim.png`) and `pyproject.toml` for "
                      "the app's version", folder)
        self.assertIn("ends with code 0, or with 1 if the fonts didn't load, if the icon couldn't be drawn, or if the "
                      "app's version couldn't be read from that `pyproject.toml` or isn't X.Y.Z, or a nightly build's "
                      "X.Y.Z.N.", folder)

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

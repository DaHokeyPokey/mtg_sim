"""The desktop app's Help > Check for updates (#85), offscreen, on throwaway settings. Fakes stand in for updates.check,
updates.download and updates.start_installer, so nothing reaches GitHub and nothing is installed. Skipped without
PySide6. tests/test_updates.py tests what the fakes stand in for."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sealed_sim  # noqa: E402
from desktop import keystore, updates, window as desktop_window  # noqa: E402
from sealed_sim import SimError  # noqa: E402

NOTES = "https://github.com/DaHokeyPokey/mtg_sim/releases/tag/v0.2.0"
BASE = "https://github.com/DaHokeyPokey/mtg_sim/releases/download/v0.2.0/"
EXE, DEB = "mtg-sim-0.2.0-setup.exe", "mtg-sim_0.2.0_amd64.deb"
WINDOWS = updates.Release("0.2.0", NOTES, EXE, BASE + EXE, BASE + "SHA256SUMS")
UBUNTU = updates.Release("0.2.0", NOTES, DEB, BASE + DEB, BASE + "SHA256SUMS")
Close = QMessageBox.StandardButton.Close


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])
    # No test may reach the network, launch Forge, start an installer or use the system's key store.
    refused = AssertionError("tests must stub network, process and key store calls")
    for owner, name in ((sealed_sim, "http_json"), (updates.urllib.request, "urlopen"), (updates.OPENER, "open"),
                        (sealed_sim.subprocess, "run"), (sealed_sim.subprocess, "Popen"),
                        *((keystore.store, call) for call in ("read", "write", "delete"))):
        refuse = mock.patch.object(owner, name, side_effect=refused)
        refuse.start()
        unittest.addModuleCleanup(refuse.stop)


class CheckForUpdatesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.go_on = threading.Event()  # a fake check or download waits for it, so the test sees it running
        self.addCleanup(self.go_on.set)
        for name in "check", "download", "start_installer":
            patch = mock.patch.object(updates, name)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)
        self.check.return_value = "0.1.0", WINDOWS
        self.download.side_effect = lambda release: self.dir / release.file
        self.window = desktop_window.MainWindow(
            lambda: QSettings(str(self.dir / "settings.ini"), QSettings.Format.IniFormat))
        self.window.show()
        self.addCleanup(self.window.close)
        # a box left open would be the next test's active modal widget
        self.addCleanup(lambda: [box.close() for box in self.window.findChildren(QMessageBox)])
        app.processEvents()

    def wait(self, condition):
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "waited too long")
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

    def box(self):
        """The message the app shows next."""
        self.wait(lambda: isinstance(box := app.activeModalWidget(), QMessageBox) and box.parent() is self.window)
        return app.activeModalWidget()

    def press(self, box, text):
        [button] = [button for button in box.buttons() if button.text() == text]
        button.click()
        self.wait(lambda: app.activeModalWidget() is not box)

    def labels(self, box):
        return [button.text() for button in box.buttons()]

    def check_for_updates(self):
        self.window.update_action.trigger()
        return self.box()

    def assert_ready_again(self):
        self.assertTrue(self.window.update_action.isEnabled())
        self.assertEqual(self.window.update_action.text(), "Check for &updates...")

    def test_it_is_in_the_help_menu_and_nothing_checks_until_it_is_clicked(self):
        menus = [m.title() for m in self.window.findChildren(QMenu) if self.window.update_action in m.actions()]
        self.assertEqual(menus, ["&Help"])
        self.assert_ready_again()
        time.sleep(0.05)
        app.processEvents()
        self.check.assert_not_called()  # no check at startup
        self.check_for_updates()
        self.check.assert_called_once_with(False)  # the latest release only: Get nightly builds is off
        self.download.assert_not_called()

    def test_the_check_takes_nightly_builds_only_when_get_nightly_builds_is_ticked(self):
        settings = self.window.new_settings()
        for saved, nightly in ((None, False), (True, True), (False, False)):
            with self.subTest(saved=saved):
                if saved is not None:
                    settings.setValue("nightly", saved)  # as Settings' OK saves it
                    settings.sync()
                self.check.reset_mock()
                self.press(self.check_for_updates(), "Not now")
                self.check.assert_called_once_with(nightly)

    def test_up_to_date(self):
        self.check.return_value = "0.1.0", None
        box = self.check_for_updates()
        self.assertEqual(box.text(), "You have version 0.1.0. No newer version has been released.")
        self.assertEqual(box.icon(), QMessageBox.Icon.Information)
        self.assertEqual(box.standardButtons(), Close)
        self.assert_ready_again()
        self.press(box, "Close")
        self.download.assert_not_called()

    def test_one_check_or_download_at_a_time_and_the_menu_says_which(self):
        self.check.side_effect = lambda nightly: self.go_on.wait(10) and ("0.1.0", WINDOWS)
        self.window.update_action.trigger()
        self.assertFalse(self.window.update_action.isEnabled())
        self.assertEqual(self.window.update_action.text(), "Checking for updates...")
        self.go_on.set()
        box = self.box()
        self.assert_ready_again()
        self.go_on.clear()
        self.download.side_effect = lambda release: self.go_on.wait(10) and self.dir / release.file
        self.press(box, "Download")
        self.assertFalse(self.window.update_action.isEnabled())
        self.assertEqual(self.window.update_action.text(), "Downloading version 0.2.0...")
        self.go_on.set()
        self.box()
        self.assert_ready_again()

    def test_a_newer_version_is_named_with_a_link_to_its_release_notes(self):
        box = self.check_for_updates()
        self.assertEqual(box.textFormat(), Qt.TextFormat.RichText)
        self.assertIn("Version 0.2.0 is out. You have version 0.1.0.", box.text())
        self.assertIn(f'<a href="{NOTES}">', box.text())
        [label] = [label for label in box.findChildren(QLabel) if label.text() == box.text()]
        self.assertTrue(label.openExternalLinks())
        self.assertTrue(label.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.assertEqual(self.labels(box), ["Download", "Not now"])
        self.press(box, "Not now")
        self.download.assert_not_called()
        self.assert_ready_again()

    def test_the_notes_link_is_escaped(self):
        self.check.return_value = "0.1.0", updates.Release("0.2.0", NOTES + '"><b>x</b>&', None, None, None)
        self.assertIn(f'<a href="{NOTES}&quot;&gt;&lt;b&gt;x&lt;/b&gt;&amp;">', self.check_for_updates().text())

    def test_a_release_without_a_file_for_this_system_has_no_download(self):
        self.check.return_value = "0.1.0", updates.Release("0.2.0", NOTES, None, None, BASE + "SHA256SUMS")
        box = self.check_for_updates()
        self.assertIn("It has no download for this system.", box.text())
        self.assertIn(f'<a href="{NOTES}">', box.text())
        self.assertEqual(self.labels(box), ["Close"])

    def test_a_failed_check_is_a_plain_message_and_can_be_tried_again(self):
        self.check.side_effect = SimError("Couldn't reach GitHub (timed out). Check your connection and try again.")
        box = self.check_for_updates()
        self.assertEqual(box.text(), "Couldn't reach GitHub (timed out). Check your connection and try again.")
        self.assertEqual(box.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(box.icon(), QMessageBox.Icon.Warning)
        self.assert_ready_again()
        self.press(box, "Close")
        self.check.side_effect = None
        self.check_for_updates()
        self.assertEqual(self.check.call_count, 2)

    def test_windows_asks_then_starts_the_installer_and_closes(self):
        self.press(self.check_for_updates(), "Download")
        self.download.assert_called_once_with(WINDOWS)
        box = self.box()
        self.assertIn("The installer for version 0.2.0 is downloaded and matches its checksum. Start it now?",
                      box.text())
        self.assertEqual(self.labels(box), ["Install and close", "Not now"])
        self.press(box, "Not now")
        self.start_installer.assert_not_called()
        self.assertTrue(self.window.isVisible())

        self.press(self.check_for_updates(), "Download")
        self.press(self.box(), "Install and close")
        self.start_installer.assert_called_once_with(self.dir / EXE)
        self.assertFalse(self.window.isVisible())

    def busy(self, name):
        """A build (name "building") or a test ("testing") that is running, as the window keeps it. Nothing runs."""
        work = mock.Mock(path=self.dir / "Week 6", cancel=threading.Event())
        setattr(self.window, name, work)
        self.addCleanup(setattr, self.window, name, None)  # before the window closes
        return work

    def assert_installer_waits(self, name, work, box):
        words = {"building": "Claude is still building decks.", "testing": "Week 6 is still being tested."}[name]
        self.assertIn(words, box.text())
        self.assertIn("The installer hasn't started, because it closes the app.", box.text())
        self.assertEqual(box.icon(), QMessageBox.Icon.Warning)
        self.assertEqual(self.labels(box), ["Install and close", "Not now"])
        self.start_installer.assert_not_called()
        self.assertTrue(self.window.isVisible())
        self.assertIs(getattr(self.window, name), work)  # it goes on
        self.assertFalse(work.cancel.is_set())
        self.assertFalse(self.window.leaving)
        self.assertEqual(work.method_calls, [])

    def test_a_running_build_keeps_the_installer_waiting_until_a_later_install_and_close(self):
        work = self.busy("building")
        self.press(self.check_for_updates(), "Download")
        self.press(self.box(), "Install and close")
        self.assert_installer_waits("building", work, box := self.box())
        self.press(box, "Install and close")  # still building
        self.assert_installer_waits("building", work, box := self.box())
        self.window.building = None  # the build is done
        self.press(box, "Install and close")
        self.start_installer.assert_called_once_with(self.dir / EXE)
        self.assertFalse(self.window.isVisible())

    def test_a_test_started_during_the_download_keeps_the_installer_waiting_until_a_new_try(self):
        self.download.side_effect = lambda release: self.go_on.wait(10) and self.dir / release.file
        self.press(self.check_for_updates(), "Download")
        work = self.busy("testing")  # started while the installer downloads
        self.go_on.set()
        self.press(self.box(), "Install and close")
        self.assert_installer_waits("testing", work, box := self.box())
        self.press(box, "Not now")
        self.assertIsNone(app.activeModalWidget())
        self.window.testing = None  # the test is done
        self.press(self.check_for_updates(), "Download")
        self.press(self.box(), "Install and close")
        self.start_installer.assert_called_once_with(self.dir / EXE)
        self.assertFalse(self.window.isVisible())

    def test_an_installer_that_cannot_start_keeps_the_app_open(self):
        self.start_installer.side_effect = PermissionError(13, "Access is denied", str(self.dir / EXE))
        self.press(self.check_for_updates(), "Download")
        self.press(self.box(), "Install and close")
        box = self.box()
        self.assertEqual(box.text(), f"Can't open {EXE}: Access is denied.")
        self.assertEqual(box.icon(), QMessageBox.Icon.Warning)
        self.assertTrue(self.window.isVisible())

    def test_ubuntu_shows_the_apt_command_ready_to_copy_and_starts_nothing(self):
        self.check.return_value = "0.1.0", UBUNTU
        self.press(self.check_for_updates(), "Download")
        self.download.assert_called_once_with(UBUNTU)
        box = self.box()
        command = updates.apt_command(self.dir / DEB)
        self.assertEqual(box.textFormat(), Qt.TextFormat.PlainText)
        self.assertTrue(box.text().endswith(f"\n\n{command}"), box.text())
        self.assertEqual(self.labels(box), ["Copy the command", "Close"])
        self.press(box, "Copy the command")
        self.assertEqual(QApplication.clipboard().text(), command)
        self.start_installer.assert_not_called()
        self.assertTrue(self.window.isVisible())

    def test_a_refused_download_is_a_plain_message_and_nothing_runs(self):
        refused = (f"The download of {EXE} doesn't match its checksum in the release's SHA256SUMS, so it was deleted. "
                   "Nothing was installed. Try again later.")
        self.download.side_effect = SimError(refused)
        self.press(self.check_for_updates(), "Download")
        box = self.box()
        self.assertEqual(box.text(), refused)
        self.assertEqual(box.icon(), QMessageBox.Icon.Warning)
        self.assertEqual(self.labels(box), ["Close"])
        self.start_installer.assert_not_called()
        self.assert_ready_again()


if __name__ == "__main__":
    unittest.main()

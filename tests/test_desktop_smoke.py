"""Smoke tests for the desktop app. They run offscreen, on a throwaway settings file, and skip without PySide6."""
import os
import runpy
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QObject, QSettings
    from PySide6.QtGui import QAccessible, QKeySequence
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QLineEdit, QMenu, QMessageBox
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sealed_sim  # noqa: E402
from desktop import keystore, look, window as desktop_window  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"
OK, CANCEL = QDialogButtonBox.StandardButton.Ok, QDialogButtonBox.StandardButton.Cancel
# The Tests tab's defaults, as OK saves them
TESTS = {"sim_games": "1000", "goldfish_games": "200", "workers": "2", "batch": "50", "game_timeout": "300",
         "java_mem": "2g", "format": "constructed"}


class FailingSettings(QSettings):
    """A store that takes the values but reports that they couldn't be written."""

    def status(self):
        return QSettings.Status.AccessError


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])
    # No test may use the system's key store: a test that needs one fakes it.
    for call in "read", "write", "delete":
        refuse = mock.patch.object(keystore.store, call, side_effect=AssertionError("tests must fake the key store"))
        refuse.start()
        unittest.addModuleCleanup(refuse.stop)


class DesktopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.ini = self.dir / "settings.ini"
        self.settings_class = QSettings
        self.store = mock.Mock(**{"read.return_value": ""})  # never the real Credential Manager or keyring
        for p in (mock.patch.object(keystore, "store", self.store), mock.patch.object(keystore, "entered", ""),
                  mock.patch.object(keystore, "saved", ""), mock.patch.object(keystore, "note", "")):
            p.start()
            self.addCleanup(p.stop)
        self.open_window()

    def saved(self):
        return self.settings_class(str(self.ini), QSettings.Format.IniFormat)

    def on_disk(self):
        """What the next start of the app would read. From a copy, or Qt could answer from memory."""
        copy = self.dir / f"copy{len(list(self.dir.iterdir()))}.ini"
        shutil.copyfile(self.ini, copy)
        settings = QSettings(str(copy), QSettings.Format.IniFormat)
        return {key: settings.value(key) for key in settings.allKeys()}

    def open_window(self):
        self.window = desktop_window.MainWindow(self.saved)
        self.window.show()
        self.addCleanup(self.window.close)

    def open_dialog(self):
        self.window.settings_action.trigger()
        dialog = app.activeModalWidget()
        self.assertIsInstance(dialog, desktop_window.SettingsDialog)
        self.addCleanup(dialog.close)
        return dialog

    def press(self, dialog, button, closes=True):
        dialog.findChild(QDialogButtonBox).button(button).click()
        self.assertEqual(dialog.isVisible(), not closes)

    def fields(self, dialog):
        return [dialog.forge_jar.text(), dialog.matchup_folder.text(), dialog.model.currentText()]

    def fill(self, dialog, forge_jar, matchup_folder, model):
        dialog.forge_jar.setText(forge_jar)
        dialog.matchup_folder.setText(matchup_folder)
        dialog.model.setCurrentText(model)

    def in_use(self):
        """The settings the app works with now."""
        settings = self.saved()
        return [settings.value("forge_jar"), settings.value("matchup_folder"), settings.value("model")]

    def shown_tests(self, dialog):
        """What the Tests tab shows, as OK would save it."""
        return {key: field.currentData() if key == "format" else field.text() for key, field in dialog.tests.items()}

    def fill_tests(self, dialog, values):
        for key, value in values.items():
            field = dialog.tests[key]
            field.setCurrentIndex(field.findData(value)) if key == "format" else field.setText(value)

    def test_defaults_when_nothing_is_saved(self):
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.in_use(), [None] * 3)
        dialog = self.open_dialog()
        self.assertEqual(self.fields(dialog), ["", "", sealed_sim.DEFAULT_MODEL])
        self.assertEqual([dialog.model.itemText(i) for i in range(dialog.model.count())],
                         [sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])
        self.assertFalse(dialog.nightly.isChecked())
        self.assertEqual(self.shown_tests(dialog), TESTS)
        self.assertEqual([dialog.tests["format"].itemText(i) for i in range(dialog.tests["format"].count())],
                         ["Constructed", "Sealed"])

    def test_the_settings_are_on_four_tabs(self):
        dialog = self.open_dialog()
        tabs = dialog.tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ["&General", "&Claude", "&Tests", "&Updates"])
        self.assertEqual(tabs.currentIndex(), 0)
        for i, fields in enumerate(((dialog.forge_jar, dialog.matchup_folder),
                                    (dialog.model, dialog.new_key, dialog.save_key, dialog.remove_key, dialog.api_key),
                                    dialog.tests.values(), (dialog.nightly,))):
            for field in fields:
                self.assertTrue(tabs.widget(i).isAncestorOf(field), (i, field))

    def test_the_tests_tab_says_java_memory_is_a_jars_limit(self):
        tab = self.open_dialog().tabs.widget(2)
        hint = " ".join(label.text() for label in tab.findChildren(QLabel))
        self.assertIn("Java memory is the most that each Forge jar may use (Java's heap limit, -Xmx): 2g is 2 GB. "
                      "forge.exe doesn't get it.", hint)  # sealed_sim.forge_command gives -Xmx only to a jar

    def test_the_tests_tab_is_saved_with_ok_and_discarded_with_cancel(self):
        new = {"sim_games": "300", "goldfish_games": "40", "workers": "3", "batch": "10", "game_timeout": "0",
               "java_mem": "4g", "format": "sealed"}
        dialog = self.open_dialog()
        self.fill_tests(dialog, new)
        self.press(dialog, CANCEL)
        self.assertEqual(self.saved().allKeys(), [])
        dialog = self.open_dialog()
        self.assertEqual(self.shown_tests(dialog), TESTS)
        self.fill_tests(dialog, new | {"batch": " 10 ", "workers": "+3"})  # the command line takes these too
        self.press(dialog, OK)
        self.assertEqual({key: self.on_disk()[key] for key in TESTS}, new)
        self.open_window()
        self.assertEqual(self.shown_tests(self.open_dialog()), new)

    def test_a_missing_or_bad_saved_tests_value_is_the_default(self):
        settings = self.saved()
        settings.setValue("workers", "5")
        settings.setValue("batch", "none")
        settings.setValue("format", "draft")
        self.assertEqual(self.shown_tests(self.open_dialog()), TESTS | {"workers": "5"})

    def test_a_bad_tests_value_is_refused_with_a_plain_message_and_nothing_is_saved(self):
        self.without_environment_key()
        for key, text, message in (
                ("sim_games", "0", "Games for a full sim must be a whole number from 1 to 100,000."),
                ("goldfish_games", "100001", "Games for goldfish must be a whole number from 1 to 100,000."),
                ("workers", "65", "Forge at once must be a whole number from 1 to 64."),
                ("batch", "ten", "Games per Forge launch must be a whole number, 1 or more."),
                ("game_timeout", "-1", "Time limit per game must be a whole number of seconds, 0 for none."),
                ("java_mem", "2 GB", "Java memory per Forge must be a number with k, m or g after it, like 2g.")):
            with self.subTest(key):
                dialog = self.open_dialog()
                dialog.new_key.setText(FAKE_KEY)
                dialog.tests[key].setText(text)
                with mock.patch.object(QAccessible, "updateAccessibility") as announce:
                    self.press(dialog, OK, closes=False)
                self.assertEqual(dialog.error.text(), message)
                self.assertEqual(announce.call_args.args[0].message(), message)
                self.assertIs(dialog.tabs.currentWidget(), dialog.tabs.widget(2))
                self.assertIs(dialog.focusWidget(), dialog.tests[key])
                self.assertEqual(self.saved().allKeys(), [])
                self.store.write.assert_not_called()  # nor the key typed with it
                self.press(dialog, CANCEL)

    def test_get_nightly_builds_is_a_check_box_that_is_off_until_ticked_and_saved_with_ok(self):
        dialog = self.open_dialog()
        self.assertIsInstance(dialog.nightly, look.CheckBox)  # the app's own, which draws its check mark
        self.assertEqual(dialog.nightly.text(), "Get &nightly builds")
        dialog.nightly.setChecked(True)
        self.press(dialog, CANCEL)
        self.assertEqual(self.saved().allKeys(), [])
        dialog = self.open_dialog()
        self.assertFalse(dialog.nightly.isChecked())
        dialog.nightly.setChecked(True)
        self.press(dialog, OK)
        self.assertIs(self.saved().value("nightly", False, bool), True)
        self.assertEqual(self.on_disk()["nightly"], "true")  # a bool, as QSettings writes one
        self.open_window()
        dialog = self.open_dialog()
        self.assertTrue(dialog.nightly.isChecked())
        dialog.nightly.setChecked(False)
        self.press(dialog, OK)
        self.assertIs(self.saved().value("nightly", True, bool), False)

    def test_settings_is_in_the_file_menu(self):
        menus = [m.title() for m in self.window.findChildren(QMenu) if self.window.settings_action in m.actions()]
        self.assertEqual(menus, ["&File"])

    def test_exit_is_last_in_the_file_menu_after_a_separator(self):
        file_menu = self.window.settings_action.associatedObjects()[0]
        settings, separator, exit_action = file_menu.actions()
        self.assertTrue(separator.isSeparator())
        self.assertIs(exit_action, self.window.exit_action)
        self.assertEqual(exit_action.text(), "E&xit")
        # Ctrl+Q on Ubuntu; Windows has no standard quit shortcut, so it gets none
        self.assertEqual(exit_action.shortcuts(), QKeySequence.keyBindings(QKeySequence.StandardKey.Quit))

    def test_exit_closes_the_window(self):
        self.window.exit_action.trigger()
        self.assertFalse(self.window.isVisible())

    def test_exit_asks_first_while_a_build_or_a_test_runs_as_the_close_button_does(self):
        for running in "building", "testing":
            with self.subTest(running), mock.patch.object(self.window, running, mock.Mock(path=self.dir / "Week 6")):
                self.window.exit_action.trigger()
                question = app.activeModalWidget()
                self.assertIsInstance(question, QMessageBox)
                self.assertEqual(question.windowTitle(), "Close the app?")
                self.assertTrue(self.window.isVisible())
                question.button(QMessageBox.StandardButton.Cancel).click()
                self.assertTrue(self.window.isVisible())

    def test_each_field_has_a_label(self):
        dialog = self.open_dialog()
        labelled = [label.buddy() for label in dialog.findChildren(QLabel)]
        for field in (dialog.forge_jar, dialog.matchup_folder, dialog.model, dialog.new_key, *dialog.tests.values()):
            self.assertIn(field, labelled)

    def test_ok_saves_and_a_new_window_has_the_saved_settings(self):
        new = ["C:/Forge, new/é.jar", "C:/matchups", "claude-sonnet-5-5"]
        dialog = self.open_dialog()
        self.fill(dialog, *new)
        self.press(dialog, OK)
        self.assertEqual(self.in_use(), new)
        self.assertEqual(self.on_disk(),
                         {**dict(zip(("forge_jar", "matchup_folder", "model"), new)), "nightly": "false", **TESTS})
        self.open_window()
        self.assertEqual(self.fields(self.open_dialog()), new)

    def test_paths_are_looked_for_only_after_ok(self):
        typed = [" C:/no such folder/forge.jar ", "//offline-server/matchups"]  # looking there can take a while
        with mock.patch.object(desktop_window.matchups, "list_matchups", return_value=[]) as look_there:
            dialog = self.open_dialog()
            self.fill(dialog, *typed, sealed_sim.DEFAULT_MODEL)
            look_there.assert_not_called()
            self.press(dialog, OK)
            look_there.assert_called_once()
        self.assertEqual(self.in_use()[:2], ["C:/no such folder/forge.jar", "//offline-server/matchups"])

    def test_spaces_and_quotes_around_a_path_are_not_saved(self):
        # Windows' Copy as path puts the quotes around it.
        for typed, saved in (('"C:/Forge 2/forge.jar"', "C:/Forge 2/forge.jar"),
                             (' "C:/Forge 2/forge.jar"  ', "C:/Forge 2/forge.jar"),
                             ("  C:/Forge 2/forge.jar ", "C:/Forge 2/forge.jar"),
                             ("C:/Forge 2/forge.jar", "C:/Forge 2/forge.jar"),
                             ('"C:/Forge 2/forge.jar', '"C:/Forge 2/forge.jar')):  # not a pair
            with self.subTest(typed), mock.patch.object(desktop_window.matchups, "list_matchups", return_value=[]):
                dialog = self.open_dialog()
                self.fill(dialog, typed, typed.replace("forge.jar", "matchups"), sealed_sim.DEFAULT_MODEL)
                self.press(dialog, OK)
                self.assertEqual(self.in_use()[:2], [saved, saved.replace("forge.jar", "matchups")])

    def test_cancel_changes_nothing(self):
        dialog = self.open_dialog()
        self.fill(dialog, "C:/Forge/forge.jar", "C:/matchups", "claude-sonnet-5-5")
        self.press(dialog, CANCEL)
        self.assertEqual(self.saved().allKeys(), [])

    def save_old_jar(self):
        """Only the jar is saved before the failure: the other two must end up not saved again."""
        self.saved().setValue("forge_jar", "C:/old.jar")
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})
        self.open_window()

    def check_failed_save(self):
        old, new = ["C:/old.jar", None, None], ["C:/new.jar", "C:/new", "claude-sonnet-5-5"]
        dialog = self.open_dialog()
        self.fill(dialog, *new)
        accepted = mock.Mock()
        dialog.accepted.connect(accepted)
        with mock.patch.object(QAccessible, "updateAccessibility") as announce:
            self.press(dialog, OK, closes=False)
        accepted.assert_not_called()
        self.assertIn("couldn't be saved", dialog.error.text())
        self.assertEqual(announce.call_args.args[0].message(), dialog.error.text())
        app.processEvents()  # lets the dialog grow for the message
        self.assertEqual(dialog.error.size().expandedTo(dialog.error.sizeHint()), dialog.error.size())
        self.assertEqual(self.fields(dialog), new)
        self.assertEqual(self.in_use(), old)
        self.press(dialog, CANCEL)
        self.open_window()
        self.assertEqual(self.in_use(), old)
        dialog = self.open_dialog()
        self.assertEqual(self.fields(dialog), ["C:/old.jar", "", sealed_sim.DEFAULT_MODEL])
        self.assertEqual(dialog.error.text(), "")

    def test_a_save_that_fails_is_reported_and_undone(self):
        self.save_old_jar()
        self.settings_class = FailingSettings
        self.open_window()
        self.check_failed_save()
        self.saved().sync()
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})

    def test_a_save_to_a_read_only_file_is_reported_and_undone(self):
        self.save_old_jar()
        self.ini.chmod(stat.S_IREAD)
        if os.access(self.ini, os.W_OK):
            self.skipTest("this user can write to read-only files")
        self.check_failed_save()
        self.ini.chmod(stat.S_IREAD | stat.S_IWRITE)
        self.saved().sync()  # a later automatic save must not bring the rejected values back
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})

    def test_ok_works_again_after_a_failed_save(self):
        self.save_old_jar()
        dialog = self.open_dialog()
        self.fill(dialog, "C:/new.jar", "C:/new", "claude-sonnet-5-5")
        self.settings_class = FailingSettings
        self.press(dialog, OK, closes=False)
        self.press(dialog, OK, closes=False)
        self.settings_class = QSettings
        self.press(dialog, OK)
        self.assertEqual(self.in_use(), ["C:/new.jar", "C:/new", "claude-sonnet-5-5"])
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/new.jar", "matchup_folder": "C:/new",
                                          "model": "claude-sonnet-5-5", "nightly": "false", **TESTS})

    def test_blank_model_falls_back_to_the_default(self):
        self.saved().setValue("model", "claude-sonnet-5-5")
        dialog = self.open_dialog()
        dialog.model.setCurrentText("  ")
        self.press(dialog, OK)
        self.assertEqual(self.saved().value("model"), sealed_sim.DEFAULT_MODEL)

    def test_a_typed_model_is_not_completed_to_a_longer_one(self):
        dialog = self.open_dialog()
        dialog.model.setFocus()
        app.processEvents()  # Qt only completes in a field that has focus
        dialog.model.lineEdit().clear()
        QTest.keyClicks(dialog.model.lineEdit(), "claude-sonnet-5")
        self.press(dialog, OK)
        self.assertEqual(self.saved().value("model"), "claude-sonnet-5")

    def test_browse_fills_the_field_and_cancelling_it_keeps_the_text(self):
        dialog = self.open_dialog()
        with mock.patch.object(desktop_window.QFileDialog, "getOpenFileName", return_value=("C:/a/forge.jar", "")), \
                mock.patch.object(desktop_window.QFileDialog, "getExistingDirectory", return_value="C:/matchups"):
            dialog.forge_jar_browse.click()
            dialog.matchup_folder_browse.click()
        with mock.patch.object(desktop_window.QFileDialog, "getOpenFileName", return_value=("", "")), \
                mock.patch.object(desktop_window.QFileDialog, "getExistingDirectory", return_value=""):
            dialog.forge_jar_browse.click()
            dialog.matchup_folder_browse.click()
        self.assertEqual([dialog.forge_jar.text(), dialog.matchup_folder.text()], ["C:/a/forge.jar", "C:/matchups"])

    def assert_not_shown(self, key):
        for obj in [self.window, *self.window.findChildren(QObject)]:  # the dialog is the window's child
            meta = obj.metaObject()
            for i in range(meta.propertyCount()):
                name = meta.property(i).name()
                self.assertNotIn(key, str(obj.property(name)), f"{meta.className()}.{name}")

    def test_the_environments_api_key_is_never_shown_or_saved_and_wins(self):
        keystore.entered = "sk-ant-fake-key-from-settings"
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY}):
            self.open_window()
            dialog = self.open_dialog()
            self.assertEqual(dialog.api_key.text(),
                             "ANTHROPIC_API_KEY is set, so the app uses that key, not one saved here.")
            self.assert_not_shown(FAKE_KEY)
            self.press(dialog, OK)
        self.assertNotIn(FAKE_KEY, self.ini.read_text(encoding="utf-8"))
        self.assertEqual(sorted(self.saved().allKeys()),
                         sorted(["forge_jar", "matchup_folder", "model", "nightly", *TESTS]))

    def test_a_missing_api_key_is_reported(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertEqual(self.open_dialog().api_key.text(), "No key is saved.")

    def without_environment_key(self):
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def test_a_key_saved_in_settings_is_never_shown_and_remove_deletes_it(self):
        self.without_environment_key()
        dialog = self.open_dialog()
        self.assertEqual(dialog.new_key.echoMode(), QLineEdit.EchoMode.Password)  # dots
        self.assertEqual(dialog.api_key.text(), "No key is saved.")
        dialog.new_key.setText(f"  {FAKE_KEY} ")
        with mock.patch.object(QAccessible, "updateAccessibility") as announce:
            dialog.save_key.click()
        self.store.write.assert_called_once_with(FAKE_KEY)
        self.assertEqual((dialog.new_key.text(), dialog.api_key.text()), ("", "A key is saved."))
        self.assertEqual(announce.call_args.args[0].message(), "A key is saved.")
        self.assertFalse(dialog.error.isVisible())
        self.assert_not_shown(FAKE_KEY)
        self.press(dialog, OK)
        self.assertNotIn(FAKE_KEY, self.ini.read_text(encoding="utf-8"))
        self.assertNotIn(FAKE_KEY, os.environ.values())  # Forge and the update installer get the app's environment
        self.assertEqual(keystore.key(), FAKE_KEY)
        dialog = self.open_dialog()
        self.assertEqual((dialog.new_key.text(), dialog.api_key.text()), ("", "A key is saved."))
        dialog.remove_key.click()
        self.store.delete.assert_called_once_with()
        self.assertEqual((dialog.api_key.text(), keystore.key()), ("No key is saved.", ""))

    def test_ok_saves_a_key_that_was_typed_but_not_saved(self):
        self.without_environment_key()
        dialog = self.open_dialog()
        dialog.new_key.setText(FAKE_KEY)
        self.press(dialog, OK)
        self.store.write.assert_called_once_with(FAKE_KEY)
        self.assertEqual(self.in_use()[2], sealed_sim.DEFAULT_MODEL)  # and the settings

    def test_a_store_that_fails_says_why_and_the_key_is_used_until_the_app_closes(self):
        self.without_environment_key()
        self.store.write.side_effect = OSError("the keyring is locked")
        dialog = self.open_dialog()
        for save in (dialog.save_key.click, lambda: self.press(dialog, OK, closes=False)):
            dialog.new_key.setText(FAKE_KEY)
            save()
            self.assertEqual(dialog.error.text(), "The key couldn't be saved: the keyring is locked. The app uses it "
                                                  "only until you close it.")
            self.assertEqual((dialog.new_key.text(), dialog.api_key.text(), keystore.key()),
                             ("", "A key is in use until you close the app. It isn't saved.", FAKE_KEY))
        self.assert_not_shown(FAKE_KEY)
        self.press(dialog, OK)  # the field is empty now: OK saves the settings
        self.assertNotIn(FAKE_KEY, self.ini.read_text(encoding="utf-8"))

    def test_what_cant_be_a_key_is_refused(self):
        self.without_environment_key()
        dialog = self.open_dialog()
        dialog.new_key.setText("sk-ant-a\tb")
        dialog.save_key.click()
        self.assertEqual(dialog.error.text(), "The key contains a line break or another character that can't be in a "
                                              "key. Copy the key again and paste it without extra characters.")
        self.store.write.assert_not_called()
        self.assertEqual((dialog.new_key.text(), dialog.api_key.text()), ("", "No key is saved."))

    def test_python_m_desktop_shows_the_main_window(self):
        self.window.close()
        visible = []

        def run_loop():
            visible.extend(w for w in app.topLevelWidgets() if w.isVisible())
            app.closeAllWindows()
            return 0
        fake_app = mock.Mock(**{"exec.side_effect": run_loop})
        self.store.read.return_value = FAKE_KEY
        self.without_environment_key()
        with mock.patch("PySide6.QtWidgets.QApplication", return_value=fake_app), \
                mock.patch("PySide6.QtCore.QSettings", side_effect=lambda *names: self.saved()) as opened, \
                self.assertRaises(SystemExit) as done:
            runpy.run_module("desktop", run_name="__main__")
        self.assertEqual(done.exception.code, 0)
        self.assertEqual([type(w) for w in visible], [desktop_window.MainWindow])
        opened.assert_called_with("mtg_sim", "mtg_sim")
        self.assertEqual(keystore.key(), FAKE_KEY)  # the saved key, read when the app started


if __name__ == "__main__":
    unittest.main()

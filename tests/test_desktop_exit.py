"""The desktop app in a process of its own: leaving it during a build, and its self-test, must end it, and end it well.
Skipped without PySide6.

Its own module, because the other test modules block subprocesses.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = """
import sys, time
from pathlib import Path
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from desktop import look
from desktop.window import MainWindow

def build(mine, opp, out_dir, model, notes, progress, stop_on_unknown):
    while True:
        progress("building", None)
        time.sleep(float(sys.argv[2]))

def close():
    window.close()
    app.activeModalWidget().button(QMessageBox.StandardButton.Close).click()

root = Path(sys.argv[1])
(root / "pool.txt").write_text("1 Shock", encoding="utf-8")
(root / "Week 6").mkdir()
app = QApplication(sys.argv[:1])
look.apply(app)
window = MainWindow(lambda: QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat), build)
window.show()
pool = str(root / "pool.txt")
window.start_build(root / "Week 6", {"my_pool": pool, "opponent_pool": pool, "notes": ""})
QTimer.singleShot(300, close)
code = app.exec()
print("left", bool(window.building), flush=True)
sys.exit(code)
"""


def errors(stderr):
    """What the app wrote to stderr, less the warning that Qt's offscreen plugin gives on every OS when a window's size
    limits change. Windows usually sends Qt's warnings to the debugger instead, so it shows on Linux."""
    return stderr.replace("This plugin does not support propagateSizeHints()\n", "")


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 isn't installed")
class ExitTest(unittest.TestCase):
    def test_leaving_during_a_build_ends_the_app_at_once_without_a_crash(self):
        for name, pause in (("waiting for a reply", 600), ("busy", 0.001)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                done = subprocess.run([sys.executable, "-c", APP, folder, str(pause)], cwd=ROOT, capture_output=True,
                                      text=True, timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
                self.assertEqual((done.returncode, done.stdout, errors(done.stderr)), (0, "left True\n", ""))


# Runs python -m desktop --self-test with the fonts from the folder in argv[1].
FONTS_FROM = """
import runpy, sys
from pathlib import Path
from desktop import look
look.FONTS = Path(sys.argv.pop(1))
runpy.run_module("desktop", run_name="__main__")
"""


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 isn't installed")
class SelfTestTest(unittest.TestCase):
    """The check of the built app runs its self-test, so it must end by itself, and fail if the fonts don't load."""

    def self_test(self, *command):
        return subprocess.run([sys.executable, *command, "--self-test"], cwd=ROOT, capture_output=True, text=True,
                              timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))

    def test_the_self_test_opens_the_main_window_and_ends_with_code_0(self):
        done = self.self_test("-m", "desktop")
        self.assertEqual((done.returncode, done.stdout, errors(done.stderr)), (0, "", ""))

    def test_the_self_test_fails_if_a_font_does_not_load(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "Cinzel.ttf").write_bytes(b"not a font")
            only_cinzel, only_cormorant = Path(folder) / "only Cinzel", Path(folder) / "only Cormorant Garamond"
            for one, file in ((only_cinzel, "Cinzel.ttf"), (only_cormorant, "CormorantGaramond.ttf")):
                one.mkdir()
                shutil.copy(ROOT / "desktop" / "fonts" / file, one)
            for fonts in (Path(folder) / "missing", Path(folder), only_cinzel, only_cormorant):
                with self.subTest(fonts.name):
                    done = self.self_test("-c", FONTS_FROM, str(fonts))
                    self.assertEqual(done.returncode, 1)
                    self.assertIn(f"The app's fonts didn't load from {fonts}.", done.stderr)


if __name__ == "__main__":
    unittest.main()

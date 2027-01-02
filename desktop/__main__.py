"""Start the desktop app: uv run python -m desktop

With --self-test, the check of the built app, it opens the main window on throwaway settings, closes it after a second
and ends with code 0, or with 1 if the fonts don't load, the icon can't be drawn, or the app's version can't be read or
isn't X.Y.Z or a nightly build's X.Y.Z.N. It needs no API key, Forge or network. Run it with QT_QPA_PLATFORM=offscreen
so no window shows."""
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from desktop import keystore, look, updates
from desktop.window import MainWindow

if __name__ == "__main__":
    app = QApplication(sys.argv)
    font_ids = look.apply(app)
    if "--self-test" in sys.argv[1:]:
        # look.apply doesn't mind a missing font, the built app must have them all
        loaded = {family for font_id in font_ids for family in QFontDatabase.applicationFontFamilies(font_id)}
        if not loaded.issuperset(look.FAMILIES):
            sys.exit(f"The app's fonts didn't load from {look.FONTS}.")
        if app.windowIcon().pixmap(32).isNull():  # also when the built app lacks the icon file
            sys.exit(f"The app's icon couldn't be drawn from {look.ICON}.")
        try:  # offline: only the file that Check for updates reads, which the built app must have
            updates.app_version()
        except (OSError, LookupError, TypeError, ValueError):  # missing, no [project].version, or not TOML
            sys.exit(f"The app's version couldn't be read from {updates.PYPROJECT}.")
        except updates.SimError as err:  # not X.Y.Z or X.Y.Z.N
            sys.exit(str(err))
        with tempfile.TemporaryDirectory() as folder:  # throwaway settings: the user's are never read or written
            window = MainWindow(lambda: QSettings(str(Path(folder) / "settings.ini"), QSettings.Format.IniFormat))
            window.show()
            QTimer.singleShot(1000, window.close)
            sys.exit(app.exec())
    keystore.load()  # not in the self-test, which never reads the user's key
    window = MainWindow(lambda: QSettings("mtg_sim", "mtg_sim"))
    window.show()
    sys.exit(app.exec())

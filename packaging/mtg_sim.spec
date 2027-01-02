# PyInstaller spec for the desktop app. Run it from the repo root:
#   uv run --group build pyinstaller --noconfirm packaging/mtg_sim.spec
# It makes dist/mtg_sim/, a folder that runs without Python: the app, the engine it imports, PySide6, the fonts with
# their licenses, the app's icon, and pyproject.toml for the app's version. Nothing else goes in: no API key, settings,
# run/ output, pool files or Forge logs. On Windows it also draws dist/mtg_sim.ico from the icon, for the .exe and for
# setup (mtg_sim.iss).
import runpy
import sys
import tomllib
from pathlib import Path

ROOT = Path(SPECPATH).parent
with open(ROOT / "pyproject.toml", "rb") as file:
    VERSION = tomllib.load(file)["project"]["version"]

# By name, so nothing else that lands in desktop/fonts goes in. look.FONTS finds them next to look.py.
FONTS = ["Cinzel.ttf", "Cinzel-OFL.txt", "CormorantGaramond.ttf", "CormorantGaramond-OFL.txt"]
ICON = ROOT / "desktop" / "mtg-sim.png"  # look.ICON finds it next to look.py

a = Analysis([str(ROOT / "desktop" / "__main__.py")], pathex=[str(ROOT)],
             datas=[*((str(ROOT / "desktop" / "fonts" / name), "desktop/fonts") for name in FONTS),
                    (str(ICON), "desktop"),
                    (str(ROOT / "pyproject.toml"), ".")])  # at the top, next to desktop/: updates.PYPROJECT

icon = version_info = None
if sys.platform == "win32":  # the icon of the .exe, its Start menu entry and its taskbar button, and its version
    from PySide6.QtCore import QBuffer, Qt
    from PySide6.QtGui import QImage

    # by path, from any folder: "import packaging" would get the packaging library that PyInstaller uses
    ico = runpy.run_path(str(Path(SPECPATH) / "ico.py"))["ico"]
    source, pngs = QImage(str(ICON)), {}
    if source.isNull() or source.width() != source.height() or source.width() < 256:
        sys.exit(f"The app's icon, {ICON}, must be a square PNG of at least 256 x 256 pixels.")
    for size in (16, 24, 32, 48, 256):  # the sizes Windows shows
        image = source.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_ARGB32)
        buffer = QBuffer()
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            sys.exit(f"The app's icon couldn't be written as a {size} px PNG.")
        pngs[size] = bytes(buffer.data())
    icon = str(Path(DISTPATH) / "mtg_sim.ico")  # next to the app folder, not in it: the .exe holds it
    Path(icon).write_bytes(ico(pngs))

    # the version in the .exe's properties
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                      VarFileInfo, VarStruct, VSVersionInfo)
    numbers = (*map(int, VERSION.split(".")), 0)[:4]  # 0.1.0 is 0.1.0.0, and a nightly's 0.1.0.7 stays as it is
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[StringFileInfo([StringTable("040904B0", [StringStruct("FileDescription", "Sealed deck sim"),
                                                       StringStruct("FileVersion", VERSION),
                                                       StringStruct("ProductName", "Sealed deck sim"),
                                                       StringStruct("ProductVersion", VERSION),
                                                       StringStruct("OriginalFilename", "mtg_sim.exe")])]),
              VarFileInfo([VarStruct("Translation", [0x0409, 0x04B0])])])

pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="mtg_sim", console=False, version=version_info, icon=icon)
coll = COLLECT(exe, a.binaries, a.datas, name="mtg_sim")

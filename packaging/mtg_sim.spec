# PyInstaller spec for the desktop app. Run it from the repo root:
#   uv run --group build pyinstaller --noconfirm packaging/mtg_sim.spec
# It makes dist/mtg_sim/, a folder that runs without Python: the app, the engine it imports, PySide6, the fonts with
# their licenses, and pyproject.toml for the app's version. Nothing else goes in: no API key, settings, run/ output,
# pool files or Forge logs.
import sys
import tomllib
from pathlib import Path

ROOT = Path(SPECPATH).parent
with open(ROOT / "pyproject.toml", "rb") as file:
    VERSION = tomllib.load(file)["project"]["version"]

# By name, so nothing else that lands in desktop/fonts goes in. look.FONTS finds them next to look.py.
FONTS = ["Cinzel.ttf", "Cinzel-OFL.txt", "CormorantGaramond.ttf", "CormorantGaramond-OFL.txt"]

a = Analysis([str(ROOT / "desktop" / "__main__.py")], pathex=[str(ROOT)],
             datas=[*((str(ROOT / "desktop" / "fonts" / name), "desktop/fonts") for name in FONTS),
                    (str(ROOT / "pyproject.toml"), ".")])  # at the top, next to desktop/: updates.PYPROJECT

version_info = None
if sys.platform == "win32":  # the version in the .exe's properties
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
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="mtg_sim", console=False, version=version_info)
coll = COLLECT(exe, a.binaries, a.datas, name="mtg_sim")

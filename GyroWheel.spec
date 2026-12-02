# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

from paths import ensure_icon_files

project_dir = Path(SPECPATH).resolve()
ico_path, png_path = ensure_icon_files(project_dir)

datas = [
    (str(project_dir / "static" / "index.html"), "static"),
    (str(project_dir / "settings.json"), "."),
    (str(project_dir / "layouts.json"), "."),
    (str(ico_path), "."),
    (str(png_path), "."),
]
binaries = []
hiddenimports = [
    "pystray._win32",
    "PIL._tkinter_finder",
    "psutil",
]

# Collect all bundled DLLs, themes, and assets for vgamepad, customtkinter, and psutil
for pkg in ("vgamepad", "customtkinter", "psutil"):
    pkg_datas, pkg_binaries, pkg_hiddenimports = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hiddenimports

a = Analysis(
    [str(project_dir / "main.py")],
    pathex=[str(project_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GyroWheel",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ico_path),
)

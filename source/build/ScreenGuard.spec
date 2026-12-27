# -*- mode: python ; coding: utf-8 -*-
"""Portable PyInstaller --onedir spec for Screen Guard (MSIX & Smart App Control safe)."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

BUILD_DIR = Path(SPECPATH).resolve()
SOURCE_DIR = BUILD_DIR.parent
ICON_PATH = BUILD_DIR / "screenguard.ico"
VERSION_FILE = BUILD_DIR / "version_info.txt"

datas = [(str(ICON_PATH), ".")]
datas += collect_data_files("sv_ttk")

a = Analysis(
    [str(SOURCE_DIR / "screenguard.py")],
    pathex=[str(SOURCE_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=["pystray._win32"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "unittest",
        "pydoc_data",
        "setuptools",
        "pytest",
        "PIL._avif",
        "PIL.AvifImagePlugin",
        "PIL._webp",
        "PIL.WebPImagePlugin",
        "PIL._imagingcms",
        "PIL.ImageCms",
        "PIL._imagingft",
        "lib2to3",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ScreenGuard",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(VERSION_FILE) if VERSION_FILE.exists() else None,
    icon=[str(ICON_PATH)] if ICON_PATH.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ScreenGuard",
)

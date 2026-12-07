# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files

datas = [('C:/Users/ASUS/Downloads/ScreenGuard/source/build/screenguard.ico', '.')]
datas += collect_data_files('sv_ttk')


a = Analysis(
    ['../screenguard.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=['pystray._win32'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['unittest', 'pydoc_data', 'setuptools', 'PIL._avif', 'PIL.AvifImagePlugin', 'PIL._webp', 'PIL.WebPImagePlugin', 'PIL._imagingcms', 'PIL.ImageCms', 'PIL._imagingft', 'lib2to3'],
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
    name='ScreenGuard',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='C:/Users/ASUS/Downloads/ScreenGuard/source/build/version_info.txt',
    icon=['C:/Users/ASUS/Downloads/ScreenGuard/source/build/screenguard.ico'],
)

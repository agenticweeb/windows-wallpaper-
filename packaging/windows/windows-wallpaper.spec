# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules('PIL')

analysis = Analysis(
    ['../../src/windows_wallpaper_launcher.py'],
    pathex=['../../src'],
    binaries=[],
    datas=[
        ('../../src/windows_wallpaper/assets', 'windows_wallpaper/assets'),
        ('../../assets/prismwall.ico', '.'),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', 'IPython'],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name='PrismWall',
    icon='../../assets/prismwall.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name='PrismWall',
)

# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir build for Ubuntu 22.04 (amd64 and arm64)."""

from pathlib import Path


PROJECT_ROOT = Path(SPECPATH).resolve().parents[1]


a = Analysis(
    [str(PROJECT_ROOT / 'dashboard.py')],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    # Runtime/site state is deliberately excluded. The launcher or the
    # application creates config and log files outside the immutable bundle.
    datas=[],
    # On Linux Pillow's _imagingtk C extension imports this helper by name.
    hiddenimports=['PIL._tkinter_finder'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySpin'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='robot-thermal-monitoring',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='robot-thermal-monitoring',
)

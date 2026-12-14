# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for a single-file WicKompress executable."""

import imageio_ffmpeg

ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

a = Analysis(
    ["wickompress_entry.py"],
    pathex=["."],
    binaries=[(ffmpeg, "ffmpeg.exe")],
    datas=[],
    hiddenimports=["tkinterdnd2", "pypdf", "pystray", "pystray._win32"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["imageio_ffmpeg", "pytest", "unittest"],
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
    name="WicKompress-GUI",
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
    icon=None,
)

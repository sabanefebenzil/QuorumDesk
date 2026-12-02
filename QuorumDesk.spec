# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

root_dir = Path(SPECPATH)
assets_dir = root_dir / "assets"
icon_path = assets_dir / "quorumdesk.ico"
icon_file = str(icon_path) if icon_path.exists() else None

datas = [
    (str(root_dir / "providers"), "providers"),
    (str(root_dir / "locales"), "locales"),
]
if assets_dir.exists():
    datas.append((str(assets_dir), "assets"))

binaries = []
hiddenimports = [
    "playwright.sync_api",
    "PySide6.QtSvg",
    "PySide6.QtXml",
]

pw_datas, pw_binaries, pw_hidden = collect_all("playwright")
datas += pw_datas
binaries += pw_binaries
hiddenimports = list(dict.fromkeys(hiddenimports + pw_hidden))

datas += collect_data_files("qfluentwidgets")
datas += collect_data_files("imageio_ffmpeg")


a = Analysis(
    [str(root_dir / "main.pyw")],
    pathex=[str(root_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "unittest", "tkinter", "customtkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="QuorumDesk",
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
    icon=icon_file,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="QuorumDesk",
)

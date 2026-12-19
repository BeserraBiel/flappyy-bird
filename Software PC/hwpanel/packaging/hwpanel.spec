# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

_SPEC_DIR = Path(SPECPATH).resolve()
_PROJECT_ROOT = _SPEC_DIR.parent
_BUILD_CONSOLE = os.environ.get("HWPANEL_BUILD_CONSOLE", "0").strip().lower() in ("1", "true", "yes")

datas = [
    (str(_PROJECT_ROOT / "libs"), "libs"),
    (str(_PROJECT_ROOT / "packaging" / "openrgb_launcher.py"), "packaging"),
    (str(_PROJECT_ROOT / "packaging" / "autostart.py"), "packaging"),
]
binaries = []
hiddenimports = [
    "backends.sensors_lhm",
    "backends.rgb_openrgb",
    "backends.osd_rtss",
    "openrgb",
    "core.alerts",
    "core.hardware_tree",
    "ui.app_window",
    "ui.theme",
    "ui.tray",
    "ui.compact_window",
    "ui.wizard",
    "ui.prefs_widgets",
    "ui.panels.dashboard",
    "ui.panels.hardware",
    "ui.panels.alerts",
    "ui.panels.lighting",
    "ui.panels.status",
    "ui.panels.rgb",
    "ui.panels.osd",
    "ui.panels.settings",
]
tmp_ret = collect_all('pythonnet')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('clr_loader')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('customtkinter')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pystray')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('PIL')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['../app.py'],
    pathex=[],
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
    [],
    exclude_binaries=True,
    name='HwPanel',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=_BUILD_CONSOLE,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='HwPanel',
)

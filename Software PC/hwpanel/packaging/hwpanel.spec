# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('C:/Users/beser/OneDrive/Desktop/projetos/Software PC/hwpanel/libs', 'libs'), ('C:/Users/beser/OneDrive/Desktop/projetos/Software PC/hwpanel/packaging/openrgb_launcher.py', 'packaging'), ('C:/Users/beser/OneDrive/Desktop/projetos/Software PC/hwpanel/packaging/autostart.py', 'packaging')]
binaries = []
hiddenimports = ['backends.sensors_lhm', 'backends.rgb_openrgb', 'backends.osd_rtss', 'openrgb', 'ui.app_window', 'ui.theme', 'ui.tray', 'ui.compact_window', 'ui.wizard', 'ui.prefs_widgets', 'ui.panels.dashboard', 'ui.panels.lighting', 'ui.panels.status', 'ui.panels.rgb', 'ui.panels.osd', 'ui.panels.settings']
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
    console=True,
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

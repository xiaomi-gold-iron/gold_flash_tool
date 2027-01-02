import ctypes.util
import os
import sys
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

BASE_DIR = os.path.abspath(os.path.join(SPECPATH, ".."))

binaries = []
_xcb_cursor = os.path.join(BASE_DIR, 'packaging', 'linux_libs', 'libxcb-cursor.so.0')
if os.path.exists(_xcb_cursor):
    binaries.append((_xcb_cursor, '.'))

for _libusb_cand in (
    '/lib/x86_64-linux-gnu/libusb-1.0.so.0',
    '/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0',
    '/usr/lib64/libusb-1.0.so.0',
    ctypes.util.find_library('usb-1.0'),
):
    if _libusb_cand and os.path.exists(_libusb_cand):
        binaries.append((os.path.realpath(_libusb_cand), '.'))
        break

datas = [
    (os.path.join(BASE_DIR, 'assets'), 'assets'),
]

hiddenimports = (
    [
        'PySide6',
        'PySide6.QtCore',
        'PySide6.QtGui',
        'PySide6.QtWidgets',
        'certifi',
        'colorama',
        'mtkclient',
        'mtkclient.config',
        'mtkclient.config.brom_config',
        'mtkclient.config.mtk_config',
        'mtkclient.config.payloads',
        'mtkclient.config.usb_ids',
        'mtkclient.Library',
        'core',
        'core.device_info',
        'core.gold_resolver',
        'core.logo_signer',
        'core.lp_metadata',
        'core.scatter_parser',
        'core.engine',
        'core.paths',
        'core.version',
        'core.updater',
        'ui',
        'ui.main_window',
        'ui.material3_theme',
        'ui.partition_table',
        'ui.widgets',
        'ui.credits',
        'ui.update_dialogs',
    ]
    + collect_submodules('Crypto')
    + collect_submodules('serial')
    + collect_submodules('usb')
    + collect_submodules('mtkclient')
)

a = Analysis(
    [os.path.join(BASE_DIR, 'app.py')],
    pathex=[BASE_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy', 'scipy', 'pandas', 'IPython'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='gold_flash_tool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(BASE_DIR, 'assets', 'icon.png')
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='gold_flash_tool',
)

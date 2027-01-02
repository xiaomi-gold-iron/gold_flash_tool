import os
import sys
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

BASE_DIR = os.path.abspath(os.path.join(SPECPATH, ".."))

binaries = []
for _dll in ('libusb-1.0.dll', 'libusb32-1.0.dll'):
    _dll_path = os.path.join(BASE_DIR, 'mtkclient', 'Windows', _dll)
    if os.path.exists(_dll_path):
        binaries.append((_dll_path, '.'))

datas = [
    (os.path.join(BASE_DIR, 'assets'), 'assets'),
    (os.path.join(BASE_DIR, 'mtkclient', 'Windows'), os.path.join('mtkclient', 'Windows')),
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
    excludes=['tkinter', 'matplotlib', 'numpy', 'scipy', 'pandas'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='GoldFlashTool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
    icon=os.path.join(BASE_DIR, 'assets', 'icon.ico')
)

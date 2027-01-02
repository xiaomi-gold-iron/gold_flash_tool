import ctypes.util
import os
import re
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

BASE_DIR = os.path.abspath(os.path.join(SPECPATH, ".."))

app_version = "1.0.0"
version_file = os.path.join(BASE_DIR, "core", "version.py")
if os.path.exists(version_file):
    with open(version_file, encoding="utf-8") as vf:
        m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', vf.read())
        if m:
            app_version = m.group(1)

binaries = []
_added_libs = set()
_env_libusb = os.environ.get("GOLD_LIBUSB_PATH", "").strip()
if _env_libusb:
    if not os.path.exists(_env_libusb):
        raise FileNotFoundError(f"GOLD_LIBUSB_PATH does not exist: {_env_libusb}")
    binaries.append((os.path.realpath(_env_libusb), '.'))
else:
    for _libusb_cand in (
        '/opt/homebrew/lib/libusb-1.0.dylib',
        '/opt/homebrew/lib/libusb-1.0.0.dylib',
        '/opt/homebrew/opt/libusb/lib/libusb-1.0.0.dylib',
        '/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib',
        '/usr/local/lib/libusb-1.0.dylib',
        '/usr/local/lib/libusb-1.0.0.dylib',
        '/usr/local/opt/libusb/lib/libusb-1.0.0.dylib',
        '/usr/local/opt/libusb/lib/libusb-1.0.dylib',
        '/opt/local/lib/libusb-1.0.dylib',
        ctypes.util.find_library('usb-1.0'),
    ):
        if _libusb_cand and os.path.exists(_libusb_cand):
            _real = os.path.realpath(_libusb_cand)
            if _real not in _added_libs:
                binaries.append((_real, '.'))
                _added_libs.add(_real)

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

_icns_path = os.path.join(BASE_DIR, 'build', 'icon.icns')
_icon_file = _icns_path if os.path.exists(_icns_path) else os.path.join(BASE_DIR, 'assets', 'icon.png')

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

if _env_libusb:
    _env_libusb_real = os.path.realpath(_env_libusb)
    a.binaries[:] = [
        entry for entry in a.binaries
        if not (
            'libusb' in os.path.basename(entry[0]).lower()
            and os.path.realpath(entry[1]) != _env_libusb_real
        )
    ]
    if not any('libusb' in os.path.basename(entry[0]).lower() for entry in a.binaries):
        raise RuntimeError(f"Expected bundled libusb missing after filtering: {_env_libusb_real}")

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='GoldFlashTool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ.get("GOLD_TARGET_ARCH") or None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='GoldFlashTool',
)

app = BUNDLE(
    coll,
    name='GoldFlashTool.app',
    icon=_icon_file,
    bundle_identifier='io.github.ayusc.goldflashtool',
    info_plist={
        'CFBundleName': 'Gold Flash Tool',
        'CFBundleDisplayName': 'Gold Flash Tool',
        'CFBundleExecutable': 'GoldFlashTool',
        'CFBundleIdentifier': 'io.github.ayusc.goldflashtool',
        'CFBundleVersion': app_version,
        'CFBundleShortVersionString': app_version,
        'NSHighResolutionCapable': True,
        'LSMinimumSystemVersion': '11.0',
    },
)

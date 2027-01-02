import sys
import os
import signal

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtGui import QPalette, QColor

from ui.material3_theme import MATERIAL3_STYLE, M3_PALETTE
from ui.main_window import MainWindow


def check_deps():
    import logging
    import certifi
    import colorama
    import serial
    import serial.tools.list_ports
    import usb.core
    import usb.util
    import usb.backend.libusb1
    from Crypto.Cipher import AES, PKCS1_OAEP
    from Crypto.Hash import SHA256, CMAC
    from Crypto.PublicKey import RSA
    from Crypto.Util import Counter
    from Crypto.Util.number import long_to_bytes, bytes_to_long
    from core.gold_resolver import resolve_gold_da, resolve_gold_preloader, resolve_gold_lk, resolve_gold_kaeru
    from core.updater import parse_version
    from core.version import APP_VERSION
    from mtkclient.config.mtk_config import MtkConfig
    from mtkclient.Library.mtk_class import Mtk
    from mtkclient.Library.DA.mtk_da_handler import DaHandler

    for asset_path in (resolve_gold_da(), resolve_gold_preloader(), resolve_gold_lk(), resolve_gold_kaeru()):
        if not os.path.exists(asset_path):
            raise FileNotFoundError(f"Missing bundled asset: {asset_path}")
    if not os.path.exists(certifi.where()):
        raise FileNotFoundError(f"Missing CA bundle: {certifi.where()}")
    if not parse_version(APP_VERSION):
        raise ValueError(f"Invalid APP_VERSION: {APP_VERSION}")

    cfg = MtkConfig(loglevel=logging.INFO)
    cfg.init_hwcode(0x989)
    mtk = Mtk(config=cfg, loglevel=logging.INFO)
    DaHandler(mtk, loglevel=logging.INFO)
    mtk.daloader.daconfig.setup()
    if mtk.daloader.daconfig.da_loader is None:
        raise RuntimeError("Failed to initialize MT6833 DA loader")
    mtk.daloader.set_da()
    if mtk.port.cdc.backend is None:
        raise RuntimeError("libusb-1.0 backend failed to initialize")
    _ = (colorama, serial, usb, AES, PKCS1_OAEP, SHA256, CMAC, RSA, Counter, long_to_bytes, bytes_to_long)


def main():
    if "--check-deps" in sys.argv:
        check_deps()
        print("DEPS_OK")
        sys.exit(0)

    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"

    app = QApplication(sys.argv)
    app.setApplicationName("gold_flash_tool")
    app.setApplicationDisplayName("Gold Flash Tool")
    app.setDesktopFileName("io.github.ayusc.gold_flash_tool")
    app.setOrganizationName("AyusChatterjee")

    app.setStyle("Fusion")
    dark_pal = QPalette()
    roles = {
        QPalette.Window: "surface_card",
        QPalette.WindowText: "text_primary",
        QPalette.Base: "surface",
        QPalette.AlternateBase: "surface_card",
        QPalette.ToolTipBase: "surface_high",
        QPalette.ToolTipText: "text_primary",
        QPalette.Text: "text_primary",
        QPalette.Button: "surface_high",
        QPalette.ButtonText: "text_primary",
        QPalette.BrightText: "primary",
        QPalette.Link: "primary",
        QPalette.Highlight: "primary",
        QPalette.HighlightedText: "on_primary",
        QPalette.PlaceholderText: "text_tertiary",
    }
    for role, color in roles.items():
        dark_pal.setColor(role, QColor(M3_PALETTE[color]))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        dark_pal.setColor(QPalette.Disabled, role, QColor(M3_PALETTE["text_tertiary"]))
    app.setPalette(dark_pal)
    app.setStyleSheet(MATERIAL3_STYLE)

    window = MainWindow()
    app.setWindowIcon(window.windowIcon())

    # Let Python process terminal interrupts while Qt is idle.
    interrupt_timer = QTimer(app)
    interrupt_timer.timeout.connect(lambda: None)
    interrupt_timer.start(200)
    signal.signal(signal.SIGINT, lambda *_: QTimer.singleShot(0, window.close))

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

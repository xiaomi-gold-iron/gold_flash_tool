import json
import os
import sys
from typing import Dict, List, Optional

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QStackedWidget, QFileDialog, QMessageBox, QProgressBar, QFrame, QLineEdit,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QCheckBox,
    QDialog, QApplication, QScrollArea, QStyle, QSizePolicy, QComboBox, QMenu
)
from PySide6.QtCore import Qt, QThread, QTimer, QPoint, QPointF, QRectF, QSize, Signal, Slot, QSignalBlocker, QSettings
from PySide6.QtGui import QIcon, QColor, QKeySequence, QShortcut, QPixmap, QPainter, QPen, QPolygonF

from core.engine import GoldEngine, CONNECTION_MODES
from core.device_info import PartitionInfo, DeviceInfo, format_size
from core.paths import get_asset_path
from core.version import APP_VERSION
from core.scatter_parser import parse_scatter_file, ScatterInfo
from core.updater import get_update_paths, apply_and_relaunch
from ui.material3_theme import MATERIAL3_STYLE, M3_PALETTE
from ui.widgets import StatusBadge, M3Card, InfoRow, ActionCard, LogTerminal, SelectionHeader, monochrome_icon, monochrome_pixmap
from ui.credits import CreditsPage
from ui.partition_table import PartitionTableWidget
from ui.update_dialogs import UpdateCheckThread, UpdateAvailableDialog, UpdateDownloadDialog

CRITICAL_PARTITIONS = {
    "preloader", "preloader_a", "preloader_b",
    "nvram", "nvdata", "protect1", "protect2",
    "proinfo", "persist", "sec1", "seccfg",
    "boot", "boot_a", "boot_b",
    "vbmeta", "vbmeta_a", "vbmeta_b",
}

SLOT_CHECKBOX_STYLE = """
    QCheckBox {
        color: #F2F2F2;
        font-weight: 600;
        font-size: 13px;
        spacing: 8px;
    }
    QCheckBox:hover {
        color: #FFFFFF;
    }
"""


class LinkProbeThread(QThread):
    result_signal = Signal(bool)

    def __init__(self, engine: GoldEngine):
        super().__init__()
        self.engine = engine

    def run(self):
        alive = False
        try:
            alive = self.engine.is_link_present()
        except Exception:
            alive = False
        self.result_signal.emit(alive)


class WorkerThread(QThread):
    log_signal = Signal(str, str)
    progress_signal = Signal(int, int, str)
    finished_signal = Signal(bool, str, object)

    def __init__(self, task_type: str, engine: GoldEngine, **kwargs):
        super().__init__()
        self.task_type = task_type
        self.engine = engine
        self.kwargs = kwargs

    def run(self):
        self.engine.log_callback = lambda level, msg: self.log_signal.emit(level, msg)
        self.engine.progress_callback = lambda cur, tot, msg: self.progress_signal.emit(cur, tot, msg)

        try:
            if self.task_type == "connect":
                res = self.engine.connect(is_reconnect=False)
                self.finished_signal.emit(res, "connect", self.engine.device_info)

            elif self.task_type == "reconnect":
                res = self.engine.connect(is_reconnect=True)
                self.finished_signal.emit(res, "reconnect", self.engine.device_info)

            elif self.task_type == "read_partitions":
                parts: List[PartitionInfo] = self.kwargs.get("partitions", [])
                out_dir = self.kwargs.get("out_dir", "")
                success = True
                for p in parts:
                    if self.engine._cancel_requested:
                        success = False
                        break
                    out_path = os.path.join(out_dir, f"{p.name}.img")
                    if not self.engine.read_partition(p.name, out_path):
                        success = False
                self.finished_signal.emit(success, "read_partitions", out_dir)

            elif self.task_type == "write_partition":
                tasks = self.kwargs.get("tasks", [])
                if not tasks:
                    part_names = self.kwargs.get("part_names", [])
                    if not part_names and "part_name" in self.kwargs:
                        part_names = [self.kwargs["part_name"]]
                    in_filepath = self.kwargs.get("in_filepath", "")
                    tasks = [{"part_name": p, "file_path": in_filepath} for p in part_names]

                tot_p = len(tasks)
                success = True
                for idx, t in enumerate(tasks, 1):
                    if self.engine._cancel_requested:
                        success = False
                        break
                    p_name = t["part_name"]
                    f_path = t["file_path"]
                    self.engine._current_partition_name = p_name
                    self.engine._current_partition_index = idx
                    self.engine._total_partitions = tot_p
                    if not self.engine.write_partition(p_name, f_path, batch_mode=(tot_p > 1)):
                        success = False
                        break
                names_done = ", ".join(t["part_name"] for t in tasks)
                self.finished_signal.emit(success, "write_partition", names_done)

            elif self.task_type == "flash_firmware":
                parts_to_flash = self.kwargs.get("partitions", [])
                res = self.engine.flash_scatter_partitions(parts_to_flash)
                self.finished_signal.emit(res, "flash_firmware", len(parts_to_flash))

            elif self.task_type == "erase_partition":
                part_names = self.kwargs.get("part_names", [])
                if not part_names and "part_name" in self.kwargs:
                    part_names = [self.kwargs["part_name"]]
                success = True
                tot_p = len(part_names)
                for idx, p_name in enumerate(part_names, 1):
                    if self.engine._cancel_requested:
                        success = False
                        break
                    self.engine._current_partition_name = p_name
                    self.engine._current_partition_index = idx
                    self.engine._total_partitions = tot_p
                    if not self.engine.erase_partition(p_name, batch_mode=(tot_p > 1)):
                        success = False
                        break
                self.finished_signal.emit(success, "erase_partition", ", ".join(part_names))

            elif self.task_type == "format_userdata":
                res = self.engine.format_userdata_metadata_cache()
                self.finished_signal.emit(res, "format_userdata", None)

            elif self.task_type == "unlock_bl":
                res = self.engine.unlock_bootloader()
                self.finished_signal.emit(res, "unlock_bl", None)

            elif self.task_type == "lock_bl":
                res = self.engine.lock_bootloader()
                self.finished_signal.emit(res, "lock_bl", None)

            elif self.task_type == "erase_frp":
                res = self.engine.erase_frp()
                self.finished_signal.emit(res, "erase_frp", None)

            elif self.task_type == "change_slot":
                target_slot = self.kwargs.get("target_slot")
                new_slot = self.engine.change_active_slot(target_slot=target_slot)
                self.finished_signal.emit(bool(new_slot), "change_slot", new_slot)

            elif self.task_type == "reboot":
                mode = self.kwargs.get("mode", "system")
                label = self.kwargs.get("label", "System")
                res = self.engine.reboot_device(mode)
                self.finished_signal.emit(res, "reboot", label)

        except Exception as e:
            self.log_signal.emit("error", f"Worker task exception: {e}")
            self.finished_signal.emit(False, self.task_type, str(e))

class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Gold Flash Tool - Redmi Note 13 5G / 13R Pro / Poco X6 Neo")
        self.resize(1180, 800)
        self.setMinimumSize(960, 660)
        self.setStyleSheet(MATERIAL3_STYLE)

        self.brand_icon = QPixmap(get_asset_path("icon.png"))
        if not self.brand_icon.isNull():
            self.setWindowIcon(QIcon(self.brand_icon))

        self.engine = GoldEngine()
        self.settings = QSettings("AyusChatterjee", "gold_flash_tool")
        self.worker: Optional[WorkerThread] = None
        self._link_probe: Optional[LinkProbeThread] = None
        self._auto_reconnect_enabled: bool = False
        self.update_thread: Optional[UpdateCheckThread] = None
        self.update_download_dialog: Optional[UpdateDownloadDialog] = None
        self._update_staging_path: str = ""
        self._update_target_path: str = ""
        self._pending_update_paths: Optional[tuple] = None
        self.scatter_info: Optional[ScatterInfo] = None

        self._init_ui()

        self._link_timer = QTimer(self)
        self._link_timer.setInterval(1200)
        self._link_timer.timeout.connect(self._poll_device_link)

        self.log_terminal.append_log("info", "Welcome to Gold Flash Tool!")

    def _init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        header_frame = QFrame()
        header_frame.setObjectName("HeaderFrame")
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(20, 14, 20, 14)
        header_layout.setSpacing(16)

        brand_icon = QLabel()
        brand_icon.setPixmap(self.brand_icon.scaled(
            42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation
        ))
        header_layout.addWidget(brand_icon)

        title_box = QVBoxLayout()
        title_box.setSpacing(2)

        app_title = QLabel("Gold Flash Tool")
        app_title.setObjectName("AppTitle")
        title_box.addWidget(app_title)

        self.app_sub = QLabel("Redmi Note 13 5G / 13R Pro / POCO X6 Neo")
        self.app_sub.setProperty("class", "Muted")
        title_box.addWidget(self.app_sub)

        header_layout.addLayout(title_box)
        header_layout.addStretch()

        self.btn_check_updates = QPushButton("Check for updates")
        self.btn_check_updates.setCursor(Qt.PointingHandCursor)
        self.btn_check_updates.clicked.connect(self._check_for_updates)
        header_layout.addWidget(self.btn_check_updates)

        self.status_badge = StatusBadge()
        header_layout.addWidget(self.status_badge)

        self.btn_quick_reboot = QPushButton()
        self.btn_quick_reboot.setObjectName("QuickRebootButton")
        self.btn_quick_reboot.setAccessibleName("Quick reboot menu")
        self.btn_quick_reboot.setToolTip("Reboot device (System / Fastboot)")
        self.btn_quick_reboot.setCursor(Qt.PointingHandCursor)
        self.btn_quick_reboot.setFixedSize(28, 28)
        self.btn_quick_reboot.setIconSize(QSize(15, 15))
        self.btn_quick_reboot.setIcon(self._make_reboot_icon())
        self.btn_quick_reboot.setEnabled(False)
        self.btn_quick_reboot.clicked.connect(self._show_quick_reboot_menu)
        header_layout.addWidget(self.btn_quick_reboot)

        main_layout.addWidget(header_frame)

        workspace = QHBoxLayout()
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(164)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 20, 12, 16)
        sidebar_layout.setSpacing(12)

        nav_label = QLabel("Workspace")
        nav_label.setObjectName("NavigationLabel")
        sidebar_layout.addWidget(nav_label)

        self.navigation = QListWidget()
        self.navigation.setObjectName("SectionNavigation")
        self.navigation.setAccessibleName("Workspace sections")
        self.navigation.setUniformItemSizes(True)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setSpacing(3)
        sidebar_layout.addWidget(self.navigation, stretch=1)

        keys = QLabel("↑ ↓  Choose section\nTab  Move to controls\nCtrl+1–6  Switch section")
        keys.setObjectName("NavigationHint")
        keys.setWordWrap(True)
        sidebar_layout.addWidget(keys)
        workspace.addWidget(sidebar)

        self.pages = QStackedWidget()
        sections = (
            ("Device", self._build_dashboard_tab),
            ("Firmware", self._build_firmware_tab),
            ("Partitions", self._build_partitions_tab),
            ("Quick tools", self._build_quick_tools_tab),
            ("Console", self._build_logs_tab),
            ("Credits", CreditsPage),
        )
        for index, (label, build_page) in enumerate(sections):
            self.pages.addWidget(build_page())
            self.navigation.addItem(label)
            self.navigation.item(index).setToolTip(f"{label} (Ctrl+{index + 1})")
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda row=index: self._select_section(row))

        self.navigation.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.navigation.setCurrentRow(0)
        workspace.addWidget(self.pages, stretch=1)
        main_layout.addLayout(workspace, stretch=1)

        bottom_frame = QFrame()
        bottom_frame.setObjectName("FooterFrame")
        bottom_layout = QHBoxLayout(bottom_frame)
        bottom_layout.setContentsMargins(24, 10, 24, 10)
        bottom_layout.setSpacing(12)

        self.status_label = QLabel("Ready • Waiting for device")
        self.status_label.setProperty("class", "Muted")
        self.status_label.setMinimumWidth(0)
        self.status_label.setWordWrap(True)
        bottom_layout.addWidget(self.status_label, stretch=1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("TransferProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedWidth(120)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(7)
        bottom_layout.addWidget(self.progress_bar)

        self.progress_label = QLabel("0%")
        self.progress_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.progress_label.setMinimumWidth(self.progress_label.fontMetrics().horizontalAdvance("100%"))
        bottom_layout.addWidget(self.progress_label)
        self.progress_bar.valueChanged.connect(self._update_progress_label)

        version = QLabel(f"v{APP_VERSION}")
        version.setProperty("class", "Muted")
        bottom_layout.addSpacing(12)
        bottom_layout.addWidget(version)

        main_layout.addWidget(bottom_frame)
        self.navigation.setFocus()

    def _select_section(self, row: int):
        self.navigation.setCurrentRow(row)
        self.navigation.setFocus(Qt.ShortcutFocusReason)

    def _build_custom_loader_picker(
        self,
        label_text: str,
        placeholder: str,
        on_select,
        on_clear,
        clear_tooltip: str,
    ):
        col = QVBoxLayout()
        col.setSpacing(4)
        col.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel(label_text)
        lbl.setStyleSheet(
            f"color: {M3_PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; border: none; background: transparent;"
        )
        col.addWidget(lbl)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.setContentsMargins(0, 0, 0, 0)

        edit = QLineEdit()
        edit.setReadOnly(True)
        edit.setAccessibleName(label_text)
        edit.setPlaceholderText(placeholder)
        edit.setFixedHeight(32)
        edit.setStyleSheet(
            f"background-color: {M3_PALETTE['surface_high']}; color: {M3_PALETTE['text_primary']}; "
            f"border: 1px solid {M3_PALETTE['outline']}; border-radius: 7px; padding: 4px 10px; font-size: 12px;"
        )
        row.addWidget(edit, stretch=1)

        btn_clear = QPushButton("×")
        btn_clear.setFixedSize(28, 32)
        btn_clear.setToolTip(clear_tooltip)
        btn_clear.setAccessibleName(clear_tooltip)
        btn_clear.setStyleSheet("padding: 0px; font-size: 14px; font-weight: 700;")
        btn_clear.setVisible(False)
        btn_clear.clicked.connect(on_clear)
        row.addWidget(btn_clear)

        btn_select = QPushButton("Select")
        btn_select.setFixedHeight(32)
        btn_select.setAccessibleName(f"Select {label_text}")
        btn_select.setStyleSheet("padding: 4px 14px; font-size: 12px;")
        btn_select.clicked.connect(on_select)
        row.addWidget(btn_select)

        col.addLayout(row)
        return col, edit, btn_clear, btn_select

    def _build_connection_picker(self):
        col = QVBoxLayout()
        col.setSpacing(4)
        col.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel("Connection")
        lbl.setStyleSheet(
            f"color: {M3_PALETTE['text_secondary']}; font-size: 11px; font-weight: 600; border: none; background: transparent;"
        )
        col.addWidget(lbl)

        self.combo_connection = QComboBox()
        self.combo_connection.setAccessibleName("Connection")
        self.combo_connection.setFixedSize(200, 32)
        arrow = get_asset_path("icon_chevron.png").replace("\\", "/")
        self.combo_connection.setStyleSheet(
            f'QComboBox::down-arrow {{ image: url("{arrow}"); width: 12px; height: 12px; }}'
        )
        self.combo_connection.setToolTip(
            "COM port: uses the MediaTek VCOM driver.\n"
            "UsbDk: raw USB access, needs UsbDk installed.\n"
            "Auto: tries UsbDk first, which can be too slow for a phone that boots normally."
        )
        for mode, label in CONNECTION_MODES.items():
            self.combo_connection.addItem(label, mode)

        self.engine.set_connection_mode(str(self.settings.value("connection_mode", "")))
        self.combo_connection.setCurrentIndex(self.combo_connection.findData(self.engine.connection_mode))
        self.combo_connection.currentIndexChanged.connect(self._on_connection_mode_changed)
        col.addWidget(self.combo_connection)
        return col

    def _on_connection_mode_changed(self, _index: int):
        mode = self.combo_connection.currentData()
        self.engine.set_connection_mode(mode)
        self.settings.setValue("connection_mode", mode)
        self._on_log("info", f"Connection set to {CONNECTION_MODES[mode]}.")

    def _make_device_action_card(
        self,
        icon_pixmap: QPixmap,
        title_text: str,
        desc_widget: QLabel,
        buttons: list,
        button_container: Optional[QWidget] = None,
    ) -> M3Card:
        card = M3Card()
        card.layout.setContentsMargins(14, 10, 14, 10)
        card.layout.setSpacing(8)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        top = QHBoxLayout()
        top.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(28, 28)
        icon_lbl.setAlignment(Qt.AlignCenter)
        icon_lbl.setStyleSheet("border: none; background: transparent;")
        if not icon_pixmap.isNull():
            icon_lbl.setPixmap(icon_pixmap)
        else:
            icon_lbl.setText("⚡")
            icon_lbl.setStyleSheet("font-size: 18px; border: none; background: transparent;")
        top.addWidget(icon_lbl)

        txt = QVBoxLayout()
        txt.setSpacing(2)
        txt.setContentsMargins(0, 0, 0, 0)
        t_lbl = QLabel(title_text)
        t_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {M3_PALETTE['text_primary']}; border: none; background: transparent;"
        )
        desc_widget.setStyleSheet(
            f"font-size: 11px; color: {M3_PALETTE['text_secondary']}; border: none; background: transparent;"
        )
        desc_widget.setWordWrap(True)
        txt.addWidget(t_lbl)
        txt.addWidget(desc_widget)
        top.addLayout(txt, stretch=1)
        card.add_layout(top)

        btn_target = button_container if button_container is not None else QWidget()
        btn_row = QHBoxLayout(btn_target)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)
        for btn in buttons:
            btn.setFixedHeight(34)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setStyleSheet("padding: 4px 10px; font-size: 12px;")
            btn_row.addWidget(btn)
        card.add_widget(btn_target)
        return card

    def _build_dashboard_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(20, 14, 20, 12)
        layout.setSpacing(12)

        # Band 1: PRELOADER USB / Device connection + Custom Preloader & Custom DA pickers
        connection = M3Card()
        connection.setProperty("class", "ConnectionCard")
        connection.layout.setContentsMargins(18, 12, 18, 12)
        connection.layout.setSpacing(10)

        content = QHBoxLayout()
        content.setSpacing(20)

        intro = QVBoxLayout()
        intro.setSpacing(4)
        mode = QLabel("PRELOADER USB")
        mode.setObjectName("ConnectionMode")
        intro.addWidget(mode)

        title = QLabel("Device connection")
        title.setObjectName("ConnectionTitle")
        intro.addWidget(title)

        hint = QLabel("Power off the phone, select Connect phone, then plug in the USB cable without holding any buttons.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {M3_PALETTE['text_secondary']}; font-size: 12px;")
        intro.addWidget(hint)
        content.addLayout(intro, stretch=1)

        actions = QVBoxLayout()
        actions.setSpacing(6)
        self.btn_connect = QPushButton("Connect phone")
        self.btn_connect.setProperty("class", "PrimaryButton")
        self.btn_connect.setFixedHeight(38)
        self.btn_connect.setMinimumWidth(160)
        self.btn_connect.clicked.connect(self._start_connection)
        actions.addWidget(self.btn_connect)

        self.btn_abort = QPushButton("Disconnect phone")
        self.btn_abort.setEnabled(False)
        self.btn_abort.setFixedHeight(34)
        self.btn_abort.setMinimumWidth(160)
        self.btn_abort.clicked.connect(self._abort_operation)
        actions.addWidget(self.btn_abort)
        content.addLayout(actions)

        connection.add_layout(content)

        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setFixedHeight(1)
        divider.setStyleSheet("background-color: #262626; border: none;")
        connection.add_widget(divider)

        pickers = QHBoxLayout()
        pickers.setSpacing(14)

        pl_col, self.edit_custom_preloader, self.btn_clear_preloader, self.btn_select_preloader = self._build_custom_loader_picker(
            "Custom Preloader",
            "Default (built-in)",
            self._select_custom_preloader,
            self._clear_custom_preloader,
            "Reset to built-in Preloader",
        )
        pickers.addLayout(pl_col, stretch=1)

        da_col, self.edit_custom_da, self.btn_clear_da, self.btn_select_da = self._build_custom_loader_picker(
            "Custom DA",
            "Default (built-in)",
            self._select_custom_da,
            self._clear_custom_da,
            "Reset to built-in DA",
        )
        pickers.addLayout(da_col, stretch=1)

        self.combo_connection = None
        if sys.platform.startswith("win32"):
            pickers.addLayout(self._build_connection_picker())

        connection.add_layout(pickers)
        layout.addWidget(connection)

        # Band 2: Horizontal 3-card action strip
        strip = QHBoxLayout()
        strip.setSpacing(12)

        reload_icon = self.style().standardIcon(QStyle.SP_BrowserReload)
        reload_pm = monochrome_pixmap(reload_icon.pixmap(24, 24).toImage()).scaled(
            22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.reboot_hint = QLabel("Connect a phone to choose where it boots.")
        self.reboot_actions = QWidget()
        reboot_system = QPushButton("System")
        reboot_system.clicked.connect(lambda: self._start_reboot("system", "System"))
        reboot_fastboot = QPushButton("Fastboot")
        reboot_fastboot.clicked.connect(lambda: self._start_reboot("fastboot", "Fastboot"))
        self.reboot_actions.setEnabled(False)
        card_reboot = self._make_device_action_card(
            reload_pm,
            "Reboot phone",
            self.reboot_hint,
            [reboot_system, reboot_fastboot],
            button_container=self.reboot_actions,
        )
        strip.addWidget(card_reboot, stretch=4)

        slot_pm = monochrome_icon("icon_slot.png")
        if not slot_pm.isNull():
            slot_pm = slot_pm.scaled(22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        btn_slot = QPushButton("Switch boot slot")
        btn_slot.clicked.connect(self._quick_change_slot)
        card_slot = self._make_device_action_card(
            slot_pm,
            "Switch boot slot",
            QLabel("Switch active slot (A / B)."),
            [btn_slot],
        )
        strip.addWidget(card_slot, stretch=3)

        trash_pm = monochrome_icon("icon_trash.png")
        if not trash_pm.isNull():
            trash_pm = trash_pm.scaled(22, 22, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        btn_wipe = QPushButton("Factory reset")
        btn_wipe.clicked.connect(self._quick_format_userdata)
        card_wipe = self._make_device_action_card(
            trash_pm,
            "Factory reset",
            QLabel("Erase userdata, metadata & cache."),
            [btn_wipe],
        )
        strip.addWidget(card_wipe, stretch=3)

        layout.addLayout(strip)

        # Band 3: Hardware & Storage details (auto-expanding, non-scrolling)
        details = QHBoxLayout()
        details.setSpacing(12)

        self.hw_card = M3Card("Hardware")
        self.hw_card.layout.setContentsMargins(18, 12, 18, 12)
        self.hw_card.layout.setSpacing(2)
        self.hw_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.row_cpu = InfoRow("CPU Type", "-", compact=True)
        self.row_hwcode = InfoRow("HW Code / Subcode", "-", compact=True)
        self.row_hwver = InfoRow("HW Version / SW Version", "-", compact=True)
        self.row_sec = InfoRow("Security Config", "-", compact=True)
        self.row_sla = InfoRow("SoC ID", "-", compact=True)
        self.row_protocol = InfoRow("Connection Protocol", "-", compact=True)

        for row in (
            self.row_cpu,
            self.row_hwcode,
            self.row_hwver,
            self.row_sec,
            self.row_sla,
            self.row_protocol,
        ):
            self.hw_card.layout.addWidget(row, stretch=1)
        details.addWidget(self.hw_card, stretch=1)

        self.storage_card = M3Card("Storage")
        self.storage_card.layout.setContentsMargins(18, 12, 18, 12)
        self.storage_card.layout.setSpacing(2)
        self.storage_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.row_st_type = InfoRow("Storage Type", "-", compact=True)
        self.row_st_vendor = InfoRow("Vendor ID / Name", "-", compact=True)
        self.row_st_id = InfoRow("UFS ID", "-", compact=True)
        self.row_st_block = InfoRow("Block Size", "-", compact=True)
        self.row_st_cap = InfoRow("User Area Capacity", "-", compact=True)
        self.row_st_boot = InfoRow("Boot Partitions", "-", compact=True)

        for row in (
            self.row_st_type,
            self.row_st_vendor,
            self.row_st_id,
            self.row_st_block,
            self.row_st_cap,
            self.row_st_boot,
        ):
            self.storage_card.layout.addWidget(row, stretch=1)
        details.addWidget(self.storage_card, stretch=1)

        layout.addLayout(details, stretch=1)
        return widget

    def _build_firmware_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)

        card_scatter = M3Card("Firmware package")
        s_layout = QHBoxLayout()
        s_layout.setSpacing(10)

        self.edit_scatter_path = QLineEdit()
        self.edit_scatter_path.setReadOnly(True)
        self.edit_scatter_path.setAccessibleName("Scatter file path")
        self.edit_scatter_path.setPlaceholderText("Select scatter file (*.txt) from extracted fastboot/stock firmware...")
        s_layout.addWidget(self.edit_scatter_path, stretch=1)

        self.btn_load_scatter = QPushButton("Choose scatter file…")
        self.btn_load_scatter.setProperty("class", "PrimaryButton")
        self.btn_load_scatter.clicked.connect(self._choose_scatter_file)
        s_layout.addWidget(self.btn_load_scatter)

        self.btn_clear_scatter = QPushButton("Clear package")
        self.btn_clear_scatter.clicked.connect(self._clear_scatter)
        s_layout.addWidget(self.btn_clear_scatter)

        card_scatter.add_layout(s_layout)

        meta_layout = QHBoxLayout()
        meta_layout.setSpacing(20)
        self.lbl_sc_plat = QLabel("Platform: -")
        self.lbl_sc_proj = QLabel("Device: -")
        self.lbl_sc_storage = QLabel("Storage: -")
        self.lbl_sc_count = QLabel("Images Found: 0")

        for lbl in (self.lbl_sc_plat, self.lbl_sc_proj, self.lbl_sc_storage, self.lbl_sc_count):
            lbl.setStyleSheet(f"color: {M3_PALETTE['text_secondary']}; font-size: 12px; font-weight: 600;")
            meta_layout.addWidget(lbl)
        meta_layout.addStretch()
        card_scatter.add_layout(meta_layout)

        layout.addWidget(card_scatter)

        self.edit_sc_search = QLineEdit()
        self.edit_sc_search.setPlaceholderText("Search partitions or image names…")
        self.edit_sc_search.setAccessibleName("Search firmware partitions and image names")
        self.edit_sc_search.setClearButtonEnabled(True)
        self.edit_sc_search.textChanged.connect(self._filter_scatter_table)
        layout.addWidget(self.edit_sc_search)

        self.scatter_table = QTableWidget()
        self.scatter_table.setColumnCount(5)
        self.firmware_selection_header = SelectionHeader(self.scatter_table, "Select all available images")
        self.scatter_table.setHorizontalHeader(self.firmware_selection_header)
        self.firmware_selection_header.selection_requested.connect(
            lambda select: self._scatter_select_all() if select else self._scatter_select_none()
        )
        self.scatter_table.setHorizontalHeaderLabels(["", "Partition", "Image file", "Image size", "Status"])
        self.scatter_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.scatter_table.setTabKeyNavigation(False)
        self.scatter_table.setAlternatingRowColors(True)
        self.scatter_table.setShowGrid(False)
        self.scatter_table.verticalHeader().setDefaultSectionSize(34)
        self.scatter_table.verticalHeader().setVisible(False)
        self.scatter_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.scatter_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Interactive)
        self.scatter_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.scatter_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Interactive)
        self.scatter_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Interactive)
        self.scatter_table.setColumnWidth(0, 34)
        self.scatter_table.setColumnWidth(1, 156)
        self.scatter_table.setColumnWidth(3, 100)
        self.scatter_table.setColumnWidth(4, 160)
        self.firmware_results = QStackedWidget()
        self.firmware_results.addWidget(self.scatter_table)
        empty = M3Card()
        empty.layout.addStretch()
        self.fw_empty_title = QLabel()
        self.fw_empty_title.setProperty("class", "SectionTitle")
        self.fw_empty_title.setAlignment(Qt.AlignCenter)
        empty.add_widget(self.fw_empty_title)
        self.fw_empty_detail = QLabel()
        self.fw_empty_detail.setProperty("class", "Muted")
        self.fw_empty_detail.setWordWrap(True)
        self.fw_empty_detail.setAlignment(Qt.AlignCenter)
        empty.add_widget(self.fw_empty_detail)
        self.btn_fw_clear_search = QPushButton("Clear search")
        self.btn_fw_clear_search.clicked.connect(self.edit_sc_search.clear)
        empty.layout.addWidget(self.btn_fw_clear_search, alignment=Qt.AlignHCenter)
        empty.layout.addStretch()
        self.firmware_results.addWidget(empty)
        layout.addWidget(self.firmware_results, stretch=1)

        review = M3Card()
        self.fw_selection = QLabel()
        self.fw_selection.setProperty("class", "SectionTitle")
        self.fw_selection.setWordWrap(True)
        review.add_widget(self.fw_selection)

        self.lbl_fw_status = QLabel()
        self.lbl_fw_status.setProperty("class", "Muted")
        self.lbl_fw_status.setWordWrap(True)
        review.add_widget(self.lbl_fw_status)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(12)

        slot_label = QLabel("Active slot:")
        slot_label.setProperty("class", "Muted")
        slot_indicator = QHBoxLayout()
        slot_indicator.setSpacing(8)
        slot_indicator.addWidget(slot_label)

        self.lbl_active_slot = QLabel("...")
        self.lbl_active_slot.setObjectName("ActiveSlotBadge")
        self.lbl_active_slot.setAccessibleName("Active Android boot slot")
        self.lbl_active_slot.setAlignment(Qt.AlignCenter)
        self.lbl_active_slot.setFixedSize(28, 28)
        self.lbl_active_slot.setEnabled(False)
        self.lbl_active_slot.setToolTip("Currently detected active Android boot slot on device")
        slot_indicator.addWidget(self.lbl_active_slot)
        action_bar.addLayout(slot_indicator)

        self.chk_flash_both_slots = QCheckBox("Flash both slots")
        self.chk_flash_both_slots.setToolTip("Flashes selected images into both slot A and slot B simultaneously")
        self.chk_flash_both_slots.setStyleSheet(SLOT_CHECKBOX_STYLE)
        self.chk_flash_both_slots.toggled.connect(self._on_flash_both_slots_toggled)
        action_bar.addWidget(self.chk_flash_both_slots)

        self.chk_invert_slot = QCheckBox("Invert slot")
        self.chk_invert_slot.setToolTip("Switches target partition slots to slot _b (e.g. boot_a -> boot_b)")
        self.chk_invert_slot.setStyleSheet(SLOT_CHECKBOX_STYLE)
        self.chk_invert_slot.toggled.connect(self._on_invert_slot_toggled)
        action_bar.addWidget(self.chk_invert_slot)

        self.btn_flash_firmware = QPushButton("Flash firmware")
        self.btn_flash_firmware.setProperty("class", "PrimaryButton")
        self.btn_flash_firmware.setMinimumWidth(148)
        self.btn_flash_firmware.setFixedHeight(40)
        self.btn_flash_firmware.setEnabled(False)
        self.btn_flash_firmware.clicked.connect(self._start_firmware_flash)
        action_bar.addStretch()
        action_bar.addWidget(self.btn_flash_firmware)

        review.add_layout(action_bar)
        layout.addWidget(review)

        self.scatter_table.itemChanged.connect(self._update_firmware_summary)
        self._filter_scatter_table("")
        return widget

    def _build_partitions_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 22, 24, 22)

        heading = QLabel("Partition manager")
        heading.setProperty("class", "PageTitle")
        layout.addWidget(heading)

        self.part_table = PartitionTableWidget()
        self.part_table.read_requested.connect(self._handle_read_partitions)
        self.part_table.write_requested.connect(self._handle_write_partition)
        self.part_table.erase_requested.connect(self._handle_erase_partition)

        layout.addWidget(self.part_table)
        return widget

    def _build_quick_tools_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        heading = QLabel("Quick tools")
        heading.setProperty("class", "PageTitle")
        layout.addWidget(heading)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        cards_layout = QVBoxLayout(container)
        cards_layout.setContentsMargins(0, 0, 4, 0)
        cards_layout.setSpacing(14)

        card_unlock = ActionCard(
            "icon_unlock.png",
            "Unlock Bootloader (Instant)",
            "Unlock your bootloader without Authorised Mi Account",
            button_text="Unlock BL",
            parent=self
        )
        card_unlock.clicked.connect(self._quick_unlock_bl)
        cards_layout.addWidget(card_unlock)

        card_lock = ActionCard(
            "icon_lock.png",
            "Spoof Lock State",
            "Spoofs your bootloader state as locked to TEE",
            button_text="Spoof Lock",
            parent=self
        )
        card_lock.clicked.connect(self._quick_lock_bl)
        cards_layout.addWidget(card_lock)

        card_frp = ActionCard(
            "icon_frp.png",
            "Remove FRP Lock",
            "Erases frp partition to remove frp lock from device",
            button_text="Erase FRP",
            parent=self
        )
        card_frp.clicked.connect(self._quick_erase_frp)
        cards_layout.addWidget(card_frp)

        card_efs = ActionCard(
            "icon_backup.png",
            "Backup Critical Partitions",
            "One-click backup of nvram, nvdata, nvcfg, protect1, protect2, proinfo, persist, persistbak, sec1, seccfg, efuse, otp, devinfo, and countrycode.",
            button_text="Backup Partitions",
            parent=self
        )
        card_efs.clicked.connect(self._quick_backup_efs)
        cards_layout.addWidget(card_efs)

        card_gpt = ActionCard(
            "icon_gpt.png",
            "Export Partition Layout (GPT Table)",
            "Save the complete GPT partition table layout as a readable JSON file for reference.",
            button_text="Export GPT",
            parent=self
        )
        card_gpt.clicked.connect(self._quick_export_gpt)
        cards_layout.addWidget(card_gpt)

        buttons = [card.btn for card in (card_unlock, card_lock, card_frp, card_efs, card_gpt)]
        for button in buttons:
            button.ensurePolished()
        button_width = max(
            180,
            *(
                max(
                    button.sizeHint().expandedTo(button.minimumSize()).width(),
                    button.fontMetrics().horizontalAdvance(button.text()) + 48,
                )
                for button in buttons
            ),
        )
        for button in buttons:
            button.setFixedWidth(button_width)

        cards_layout.addStretch()
        scroll.setWidget(container)
        layout.addWidget(scroll)
        return widget

    def _build_logs_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)

        tb = QHBoxLayout()
        tb.setSpacing(8)

        lbl = QLabel("Live console")
        lbl.setProperty("class", "SectionTitle")
        tb.addWidget(lbl)
        tb.addStretch()

        btn_copy = QPushButton("Copy Logs")
        btn_copy.clicked.connect(self._copy_logs)
        tb.addWidget(btn_copy)

        btn_save = QPushButton("Save to File...")
        btn_save.clicked.connect(self._save_logs_to_file)
        tb.addWidget(btn_save)

        btn_clear = QPushButton("Clear Console")
        btn_clear.clicked.connect(self._clear_logs)
        tb.addWidget(btn_clear)

        layout.addLayout(tb)

        self.log_terminal = LogTerminal()
        layout.addWidget(self.log_terminal)
        return widget


    def _set_custom_loader_controls_enabled(self, enabled: bool):
        for widget in (
            getattr(self, "btn_select_preloader", None),
            getattr(self, "btn_clear_preloader", None),
            getattr(self, "btn_select_da", None),
            getattr(self, "btn_clear_da", None),
            getattr(self, "combo_connection", None),
        ):
            if widget is not None:
                widget.setEnabled(enabled)

    def _apply_custom_preloader(self, filepath: Optional[str]):
        cleaned = (filepath or "").strip()
        if cleaned:
            self.engine.set_custom_preloader(cleaned)
            self.edit_custom_preloader.setText(os.path.basename(cleaned))
            self.edit_custom_preloader.setToolTip(cleaned)
            self.btn_clear_preloader.setVisible(True)
            self._on_log("info", f"Custom Preloader selected: {cleaned}")
        else:
            self.engine.set_custom_preloader(None)
            self.edit_custom_preloader.clear()
            self.edit_custom_preloader.setToolTip("")
            self.btn_clear_preloader.setVisible(False)
            self._on_log("info", "Custom Preloader cleared; using built-in Preloader.")

    def _select_custom_preloader(self):
        if self.engine.is_connected or (self.worker is not None and self.worker.isRunning()):
            return
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Select Custom Preloader Binary",
            "",
            "Preloader Files (*.bin *.img);;All Files (*)",
        )
        if filepath:
            self._apply_custom_preloader(filepath)

    def _clear_custom_preloader(self):
        if self.engine.is_connected or (self.worker is not None and self.worker.isRunning()):
            return
        self._apply_custom_preloader(None)

    def _apply_custom_da(self, filepath: Optional[str]):
        cleaned = (filepath or "").strip()
        if cleaned:
            self.engine.set_custom_da(cleaned)
            self.edit_custom_da.setText(os.path.basename(cleaned))
            self.edit_custom_da.setToolTip(cleaned)
            self.btn_clear_da.setVisible(True)
            self._on_log("info", f"Custom DA selected: {cleaned}")
        else:
            self.engine.set_custom_da(None)
            self.edit_custom_da.clear()
            self.edit_custom_da.setToolTip("")
            self.btn_clear_da.setVisible(False)
            self._on_log("info", "Custom DA cleared; using built-in DA.")

    def _select_custom_da(self):
        if self.engine.is_connected or (self.worker is not None and self.worker.isRunning()):
            return
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Select Custom Download Agent (DA)",
            "",
            "Download Agent Files (*.bin);;All Files (*)",
        )
        if filepath:
            self._apply_custom_da(filepath)

    def _clear_custom_da(self):
        if self.engine.is_connected or (self.worker is not None and self.worker.isRunning()):
            return
        self._apply_custom_da(None)

    def _update_connection_ui(
        self,
        is_connected: bool,
        chip_name: str = "Dimensity 6080",
        worker_busy: Optional[bool] = None,
    ):
        if worker_busy is None:
            worker_busy = self.worker is not None and self.worker.isRunning()
        self.reboot_hint.setText(
            "Rebooting ends the current USB session." if is_connected
            else "Connect a phone to choose where it boots."
        )
        self._set_custom_loader_controls_enabled(not is_connected and not worker_busy)
        self.btn_quick_reboot.setEnabled(is_connected and not worker_busy)
        if is_connected:
            self.btn_connect.setEnabled(False)
            self.btn_connect.setText("Phone connected")
            self.btn_abort.setText("Disconnect phone")
            self.btn_abort.setEnabled(True)
            self.reboot_actions.setEnabled(not worker_busy)
            self.app_sub.setText(f"Redmi Note 13 5G / 13R Pro / POCO X6 Neo ({chip_name})")
            self.status_badge.set_connected("CONNECTED")
            active_slot = getattr(self.engine.device_info, "active_slot", "a")
            self.lbl_active_slot.setText(active_slot)
            self.lbl_active_slot.setEnabled(True)
            if self.scatter_info and len(self.scatter_info.downloadable_partitions) > 0:
                self.btn_flash_firmware.setEnabled(not worker_busy)
        else:
            self.btn_connect.setEnabled(not worker_busy)
            self.btn_connect.setText("Connect phone")
            self.btn_abort.setText("Disconnect phone")
            self.btn_abort.setEnabled(worker_busy)
            self.reboot_actions.setEnabled(False)
            self.app_sub.setText("Redmi Note 13 5G / 13R Pro / POCO X6 Neo")
            if not worker_busy:
                self.status_badge.set_idle("IDLE")
            self.lbl_active_slot.setText("—")
            self.lbl_active_slot.setEnabled(False)
            self.btn_flash_firmware.setEnabled(False)
        self._update_firmware_summary()

    @staticmethod
    def _make_reboot_icon() -> QIcon:
        """Render a crisp 2x circular reboot icon with normal and disabled states."""
        icon = QIcon()
        for mode, hex_color in ((QIcon.Normal, "#F2F2F2"), (QIcon.Disabled, "#5A5A5A")):
            pm = QPixmap(32, 32)
            pm.setDevicePixelRatio(2.0)
            pm.fill(Qt.transparent)
            painter = QPainter(pm)
            painter.setRenderHint(QPainter.Antialiasing)
            color = QColor(hex_color)
            pen = QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            painter.drawArc(QRectF(3.0, 3.0, 10.0, 10.0), 45 * 16, 285 * 16)
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            arrow = QPolygonF([
                QPointF(13.2, 2.2),
                QPointF(13.4, 6.2),
                QPointF(9.4, 5.7),
            ])
            painter.drawPolygon(arrow)
            painter.end()
            icon.addPixmap(pm, mode)
        return icon

    def _show_quick_reboot_menu(self):
        if not self.engine.is_connected or (self.worker is not None and self.worker.isRunning()):
            return
        menu = QMenu(self)
        act_system = menu.addAction("Reboot to System")
        act_fastboot = menu.addAction("Reboot to Fastboot")
        chosen = menu.exec(self.btn_quick_reboot.mapToGlobal(QPoint(0, self.btn_quick_reboot.height() + 4)))
        if chosen == act_system:
            self._start_reboot("system", "System")
        elif chosen == act_fastboot:
            self._start_reboot("fastboot", "Fastboot")

    def _poll_device_link(self):
        if not self.engine.is_connected or not self._auto_reconnect_enabled:
            self._link_timer.stop()
            return
        if self.worker is not None and self.worker.isRunning():
            return
        if self._link_probe is not None and self._link_probe.isRunning():
            return
        self._link_probe = LinkProbeThread(self.engine)
        self._link_probe.result_signal.connect(self._on_link_probe_result)
        self._link_probe.start()

    @Slot(bool)
    def _on_link_probe_result(self, alive: bool):
        if alive or not self.engine.is_connected or not self._auto_reconnect_enabled:
            return
        if self.worker is not None and self.worker.isRunning():
            return
        self._on_link_lost()

    def _on_link_lost(self):
        self._link_timer.stop()
        self.engine.log_callback = lambda level, msg: self._on_log(level, msg)
        self.engine.handle_connection_lost()
        self._reset_device_info_ui()
        self._start_worker(
            "reconnect",
            "Lost connection to device! Waiting to reconnect in PreLoader mode...",
            badge_text="RECONNECTING...",
            abort_label="Cancel reconnect",
        )

    def _is_worker_busy(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _start_worker(
        self,
        task_type: str,
        status_text: str,
        badge_text: Optional[str] = None,
        initial_progress: int = 0,
        abort_label: str = "Disconnect phone",
        **kwargs,
    ) -> bool:
        if self._is_worker_busy():
            QMessageBox.warning(
                self,
                "Operation in progress",
                "Wait for the current operation to finish, then try again.",
            )
            return False

        self._link_timer.stop()
        self.btn_connect.setEnabled(False)
        self.btn_abort.setText(abort_label)
        self.btn_abort.setEnabled(True)
        self.btn_quick_reboot.setEnabled(False)
        self.reboot_actions.setEnabled(False)
        self.btn_flash_firmware.setEnabled(False)
        self._set_custom_loader_controls_enabled(False)
        if badge_text:
            self.status_badge.set_busy(badge_text)
        self.status_label.setText(status_text)
        self.progress_bar.setValue(initial_progress)

        self.worker = WorkerThread(task_type, self.engine, **kwargs)
        self.worker.log_signal.connect(self._on_log)
        self.worker.progress_signal.connect(self._on_progress)
        self.worker.finished_signal.connect(self._on_worker_finished)
        self.worker.start()
        return True

    def _apply_connected_device_info(self, info: DeviceInfo, status_prefix: str = "Device Connected"):
        self._update_connection_ui(True, info.cpu, worker_busy=False)
        logical_cnt = sum(1 for p in info.partitions if p.is_logical)
        gpt_cnt = len(info.partitions) - logical_cnt
        if logical_cnt:
            part_summary = f"{gpt_cnt} GPT + {logical_cnt} Dynamic Partitions Loaded"
        else:
            part_summary = f"{len(info.partitions)} GPT Partitions Loaded"
        self.status_label.setText(f"{status_prefix} • {part_summary}")

        self.row_cpu.set_value(info.cpu)
        self.row_hwcode.set_value(f"{info.hw_code} / {info.hw_sub_code}")
        self.row_hwver.set_value(f"{info.hw_ver} / {info.sw_ver}")
        self.row_sec.set_value(f"SBC: {info.sbc_enabled} | SLA: {info.sla_enabled} | DAA: {info.daa_enabled}")
        soc_id = (info.soc_id or "").strip()
        if len(soc_id) > 24:
            self.row_sla.set_value(f"{soc_id[:12]}...{soc_id[-12:]}")
            self.row_sla.val_lbl.setToolTip(soc_id)
        else:
            self.row_sla.set_value(soc_id or "-")
            self.row_sla.val_lbl.setToolTip("")
        self.row_protocol.set_value(info.connection_mode)

        self.row_st_type.set_value(info.storage.storage_type)
        self.row_st_vendor.set_value(info.storage.vendor_name)
        self.row_st_id.set_value(info.storage.ufs_id)
        self.row_st_block.set_value(f"{info.storage.block_size} bytes (0x{info.storage.block_size:x})")
        self.row_st_cap.set_value(info.storage.userarea_size)
        self.row_st_boot.set_value(info.storage.lk_boot)

        self.part_table.load_partitions(info.partitions)
        if self.scatter_info:
            scatter_map = {sp.name.lower(): sp.file_path for sp in self.scatter_info.downloadable_partitions}
            self.part_table.apply_scatter_mapping(scatter_map)

    def _reset_device_info_ui(self):
        self.row_cpu.set_value("-")
        self.row_hwcode.set_value("-")
        self.row_hwver.set_value("-")
        self.row_sec.set_value("-")
        self.row_sla.set_value("-")
        self.row_sla.val_lbl.setToolTip("")
        self.row_protocol.set_value("-")
        self.row_st_type.set_value("-")
        self.row_st_vendor.set_value("-")
        self.row_st_id.set_value("-")
        self.row_st_block.set_value("-")
        self.row_st_cap.set_value("-")
        self.row_st_boot.set_value("-")

    def _show_phone_not_connected(self):
        QMessageBox.warning(
            self,
            "Phone not connected",
            "Connect your phone in Preloader mode from the Device tab, then try again.",
        )

    def _start_reboot(self, mode: str, label: str):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return
        self._auto_reconnect_enabled = False
        self._start_worker(
            "reboot",
            f"Rebooting phone to {label}...",
            badge_text="REBOOTING...",
            initial_progress=25,
            mode=mode,
            label=label,
        )

    def _start_connection(self):
        self._auto_reconnect_enabled = True
        self._start_worker(
            "connect",
            "Waiting for Preloader / BROM mode. Plug in the powered-off phone.",
            badge_text="CONNECTING...",
            initial_progress=0,
            abort_label="Cancel connect",
        )

    def _abort_operation(self):
        self._auto_reconnect_enabled = False
        self._link_timer.stop()
        if self.worker and self.worker.isRunning():
            was_reconnect = self.worker.task_type == "reconnect"
            self.status_label.setText("Cancelling reconnect..." if was_reconnect else "Aborting operation...")
            self.btn_abort.setEnabled(False)
            self.engine.cancel()
            if not self.worker.wait(1000):
                self.worker.terminate()
                self.worker.wait(200)
            self._update_connection_ui(self.engine.is_connected, worker_busy=False)
            if not self.engine.is_connected:
                self._reset_device_info_ui()
            self.status_label.setText("Auto-reconnect cancelled." if was_reconnect else "Operation aborted by user.")
            self.progress_bar.setValue(0)
            self._on_log("warning", "Auto-reconnect cancelled by user." if was_reconnect else "Operation cancelled cleanly.")
        elif self.engine.is_connected:
            self.engine.disconnect()
            self._update_connection_ui(False, worker_busy=False)
            self.status_label.setText("Device disconnected.")
            self._reset_device_info_ui()
            self._on_log("info", "Device disconnected by user.")

    def _choose_scatter_file(self):
        filepath, _ = QFileDialog.getOpenFileName(
            self, "Select MediaTek Scatter File (*.txt)",
            "", "MediaTek Scatter Files (*.txt);;Text Files (*.txt)"
        )
        if not filepath:
            return

        if not filepath.lower().endswith(".txt"):
            QMessageBox.critical(self, "Invalid scatter file", "Choose a MediaTek scatter file with a .txt extension.")
            return

        self._load_scatter_path(filepath)

    def _load_scatter_path(self, filepath: str):
        info = parse_scatter_file(filepath)
        if not info or not info.partitions:
            QMessageBox.warning(self, "Could not load scatter file", "No partitions could be read. Check that you selected the scatter file from the extracted firmware package.")
            return

        plat = (info.platform or "").strip().upper()
        proj = (info.project or "").strip().lower()
        if (plat and plat != "MT6833") or (proj and "gold" not in proj and "iron" not in proj):
            QMessageBox.warning(
                self,
                "Unsupported scatter file",
                f"This scatter file targets {info.project} ({info.platform}).\n\n"
                "Choose firmware for a supported gold or iron device (MT6833)."
            )
            self._on_log("error", f"Rejected scatter file for unsupported target: platform={info.platform}, project={info.project}")
            return

        self.scatter_info = info
        self.edit_scatter_path.setText(filepath)
        self.lbl_sc_plat.setText(f"Platform: {info.platform}")
        self.lbl_sc_proj.setText(f"Device: {info.project}")
        self.lbl_sc_storage.setText(f"Storage: {info.storage}")

        downloadable = info.downloadable_partitions
        self.lbl_sc_count.setText(f"Images Found: {len(downloadable)} / {len(info.partitions)}")

        with QSignalBlocker(self.scatter_table):
            self.scatter_table.setRowCount(len(info.partitions))
            scatter_map: Dict[str, str] = {}

            for row, sp in enumerate(info.partitions):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                if sp.file_exists:
                    chk_item.setCheckState(Qt.Checked)
                    scatter_map[sp.name.lower()] = sp.file_path
                else:
                    chk_item.setCheckState(Qt.Unchecked)
                self.scatter_table.setItem(row, 0, chk_item)

                item_name = QTableWidgetItem(sp.name)
                item_name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.scatter_table.setItem(row, 1, item_name)

                item_file = QTableWidgetItem(sp.file_name)
                item_file.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.scatter_table.setItem(row, 2, item_file)

                item_size = QTableWidgetItem(sp.human_size)
                item_size.setData(Qt.UserRole, sp.file_size_bytes if sp.file_exists else None)
                item_size.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.scatter_table.setItem(row, 3, item_size)

                if sp.file_exists:
                    item_st = QTableWidgetItem("● Loaded")
                    item_st.setForeground(QColor("#F2F2F2"))
                elif sp.file_name.upper() == "NONE":
                    item_st = QTableWidgetItem("○ Skipped")
                    item_st.setForeground(QColor("#8C8C8C"))
                else:
                    item_st = QTableWidgetItem("⚠️ Missing Image")
                    item_st.setForeground(QColor("#D0D0D0"))
                item_st.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.scatter_table.setItem(row, 4, item_st)

        self._update_scatter_table_slots()

        self.part_table.apply_scatter_mapping(scatter_map)
        self._on_log("success", f"Loaded scatter file: {os.path.basename(filepath)} with {len(downloadable)} valid firmware image(s).")

    def _filter_scatter_table(self, query: str):
        query = query.strip().lower()
        visible = 0
        for row in range(self.scatter_table.rowCount()):
            name_item = self.scatter_table.item(row, 1)
            file_item = self.scatter_table.item(row, 2)
            show = any(item and query in item.text().lower() for item in (name_item, file_item))
            self.scatter_table.setRowHidden(row, not show)
            visible += int(show)

        loaded = self.scatter_table.rowCount()
        self.firmware_results.setCurrentIndex(0 if visible else 1)
        self.fw_empty_title.setText("No matching partitions" if loaded else "No firmware package loaded")
        self.fw_empty_detail.setText(
            "Try a different partition or image name." if loaded
            else "Choose a MediaTek scatter text file from an extracted firmware package."
        )
        self.btn_fw_clear_search.setVisible(bool(query))
        self.btn_clear_scatter.setEnabled(bool(loaded))
        self._update_firmware_summary()

    def _update_firmware_summary(self):
        selected = hidden = missing = total_bytes = 0
        eligible = selected_eligible = 0
        for row in range(self.scatter_table.rowCount()):
            check = self.scatter_table.item(row, 0)
            size = self.scatter_table.item(row, 3)
            image_bytes = size.data(Qt.UserRole) if size else None
            eligible += int(image_bytes is not None)
            if check and check.checkState() == Qt.Checked:
                selected += 1
                hidden += int(self.scatter_table.isRowHidden(row))
                missing += int(image_bytes is None)
                selected_eligible += int(image_bytes is not None)
                total_bytes += image_bytes or 0

        count = f"{selected} selected"
        if hidden:
            count += f" ({hidden} hidden by search)"
        self.fw_selection.setText(f"{count}  ·  {format_size(total_bytes)} of images")
        if missing:
            detail = f"{missing} selected partition(s) have no listed image."
        elif not self.scatter_info:
            detail = "Load a firmware package to review its images."
        elif not eligible:
            detail = "No images found. Check that the firmware is fully extracted."
        elif not self.engine.is_connected:
            detail = "Connect a phone to flash the selected images."
        else:
            detail = "Review the selection and slot options before flashing."
        self.lbl_fw_status.setText(detail)
        self.firmware_selection_header.update_selection(selected, eligible, selected_eligible)

    def _scatter_select_all(self):
        with QSignalBlocker(self.scatter_table):
            for row in range(self.scatter_table.rowCount()):
                check = self.scatter_table.item(row, 0)
                size = self.scatter_table.item(row, 3)
                if check and size and size.data(Qt.UserRole) is not None:
                    check.setCheckState(Qt.Checked)
        self._update_firmware_summary()

    def _scatter_select_none(self):
        with QSignalBlocker(self.scatter_table):
            for row in range(self.scatter_table.rowCount()):
                chk_item = self.scatter_table.item(row, 0)
                if chk_item:
                    chk_item.setCheckState(Qt.Unchecked)
        self._update_firmware_summary()


    def _on_flash_both_slots_toggled(self, checked: bool):
        if checked and self.chk_invert_slot.isChecked():
            self.chk_invert_slot.blockSignals(True)
            self.chk_invert_slot.setChecked(False)
            self.chk_invert_slot.blockSignals(False)
        self._update_scatter_table_slots()

    def _on_invert_slot_toggled(self, checked: bool):
        if checked and self.chk_flash_both_slots.isChecked():
            self.chk_flash_both_slots.blockSignals(True)
            self.chk_flash_both_slots.setChecked(False)
            self.chk_flash_both_slots.blockSignals(False)
        self._update_scatter_table_slots()

    def _update_scatter_table_slots(self):
        if not self.scatter_info:
            return

        flash_both = self.chk_flash_both_slots.isChecked()
        invert_slot = self.chk_invert_slot.isChecked()

        base_images = {}
        for sp in self.scatter_info.partitions:
            p_name = sp.name.lower()
            if sp.file_exists:
                if p_name.endswith("_a"):
                    base_images[p_name[:-2]] = sp
                elif p_name in ["preloader", "preloader_a"]:
                    base_images["preloader"] = sp

        downloadable_count = 0

        with QSignalBlocker(self.scatter_table):
            for row, sp in enumerate(self.scatter_info.partitions):
                p_name = sp.name.lower()
                chk_item = self.scatter_table.item(row, 0)
                file_item = self.scatter_table.item(row, 2)
                size_item = self.scatter_table.item(row, 3)
                stat_item = self.scatter_table.item(row, 4)
                if not chk_item or not file_item or not size_item or not stat_item:
                    continue

                is_slot_a = p_name.endswith("_a") or p_name == "preloader_a"
                is_slot_b = p_name.endswith("_b") or p_name == "preloader_b"
                base_name = p_name[:-2] if (p_name.endswith("_a") or p_name.endswith("_b")) else p_name
                if p_name in ["preloader_a", "preloader_b"]:
                    base_name = "preloader"

                if is_slot_b and base_name in base_images:
                    source_sp = base_images[base_name]
                    if flash_both:
                        chk_item.setCheckState(Qt.Checked)
                        file_item.setText(source_sp.file_name)
                        size_item.setText(source_sp.human_size)
                        size_item.setData(Qt.UserRole, source_sp.file_size_bytes)
                        stat_item.setText("● Loaded (Slot B)")
                        stat_item.setForeground(QColor("#F2F2F2"))
                        downloadable_count += 1
                    elif invert_slot:
                        chk_item.setCheckState(Qt.Checked)
                        file_item.setText(source_sp.file_name)
                        size_item.setText(source_sp.human_size)
                        size_item.setData(Qt.UserRole, source_sp.file_size_bytes)
                        stat_item.setText("● Loaded (Slot B)")
                        stat_item.setForeground(QColor("#F2F2F2"))
                        downloadable_count += 1
                    else:
                        chk_item.setCheckState(Qt.Unchecked)
                        file_item.setText("NONE" if sp.file_name.upper() == "NONE" else sp.file_name)
                        size_item.setText("0 B" if sp.file_name.upper() == "NONE" else sp.human_size)
                        size_item.setData(Qt.UserRole, None)
                        stat_item.setText("○ Skipped")
                        stat_item.setForeground(QColor("#8C8C8C"))

                elif is_slot_a and base_name in base_images:
                    source_sp = base_images[base_name]
                    if invert_slot:
                        chk_item.setCheckState(Qt.Unchecked)
                        file_item.setText("NONE")
                        size_item.setText("0 B")
                        size_item.setData(Qt.UserRole, None)
                        stat_item.setText("○ Skipped (Inverted)")
                        stat_item.setForeground(QColor("#8C8C8C"))
                    else:
                        chk_item.setCheckState(Qt.Checked)
                        file_item.setText(source_sp.file_name)
                        size_item.setText(source_sp.human_size)
                        size_item.setData(Qt.UserRole, source_sp.file_size_bytes)
                        stat_item.setText("● Loaded")
                        stat_item.setForeground(QColor("#F2F2F2"))
                        downloadable_count += 1

                else:
                    if sp.file_exists:
                        chk_item.setCheckState(Qt.Checked)
                        downloadable_count += 1

        self.btn_flash_firmware.setEnabled(self.engine.is_connected and downloadable_count > 0)
        self.lbl_sc_count.setText(f"Images Found: {downloadable_count} / {len(self.scatter_info.partitions)}")
        self._filter_scatter_table(self.edit_sc_search.text())

    def _clear_scatter(self):
        self.scatter_info = None
        self.edit_scatter_path.clear()
        self.scatter_table.setRowCount(0)
        self.chk_flash_both_slots.blockSignals(True)
        self.chk_flash_both_slots.setChecked(False)
        self.chk_flash_both_slots.blockSignals(False)
        self.chk_invert_slot.blockSignals(True)
        self.chk_invert_slot.setChecked(False)
        self.chk_invert_slot.blockSignals(False)
        self.lbl_sc_plat.setText("Platform: -")
        self.lbl_sc_proj.setText("Device: -")
        self.lbl_sc_storage.setText("Storage: -")
        self.lbl_sc_count.setText("Images Found: 0")
        self.btn_flash_firmware.setEnabled(False)
        self.edit_sc_search.clear()
        self._filter_scatter_table("")
        self.part_table.reset_scatter_mapping()

    def _start_firmware_flash(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        if not self.scatter_info:
            QMessageBox.warning(self, "Firmware package needed", "Choose a scatter file on the Firmware page, then try again.")
            return

        flash_list = []
        for row in range(self.scatter_table.rowCount()):
            chk_item = self.scatter_table.item(row, 0)
            if chk_item and chk_item.checkState() == Qt.Checked:
                sp = self.scatter_info.partitions[row]
                p_name = sp.name
                file_item = self.scatter_table.item(row, 2)
                f_name = file_item.text().strip() if file_item else sp.file_name

                f_path = sp.file_path
                if not f_path or not os.path.exists(f_path):
                    cand = os.path.join(self.scatter_info.directory, f_name)
                    if os.path.exists(cand):
                        f_path = cand

                if not f_path or not os.path.exists(f_path):
                    base_name = p_name[:-2] if (p_name.endswith("_a") or p_name.endswith("_b")) else p_name
                    if p_name in ["preloader_a", "preloader_b"]:
                        base_name = "preloader"
                    for ext in [".img", ".bin"]:
                        cand = os.path.join(self.scatter_info.directory, f"{base_name}{ext}")
                        if os.path.exists(cand):
                            f_path = cand
                            break

                if not f_path or not os.path.exists(f_path):
                    QMessageBox.warning(self, "Firmware image missing", f"Could not find {f_name} for {p_name}. Check that the firmware package is fully extracted.")
                    return

                flash_list.append({"part_name": p_name, "file_path": f_path})

        if not flash_list:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return

        crit_selected = [p["part_name"] for p in flash_list if p["part_name"].lower() in CRITICAL_PARTITIONS]
        if crit_selected:
            crit_str = ", ".join(crit_selected)
            reply1 = QMessageBox.warning(
                self, "Critical partitions selected",
                f"Your selection of {len(flash_list)} partitions includes these critical partitions:\n{crit_str}\n\n"
                "Flashing them can cause loss of IMEI, modem functionality, or the ability to boot. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply1 != QMessageBox.Yes:
                return

            reply2 = QMessageBox.critical(
                self, "Final confirmation: Flash firmware",
                f"Flash the {len(flash_list)} selected partitions, including {crit_str}?\n\n"
                "This action cannot be undone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply2 != QMessageBox.Yes:
                return
        else:
            names_str = ", ".join([p["part_name"] for p in flash_list[:6]])
            if len(flash_list) > 6:
                names_str += f" and {len(flash_list) - 6} more..."

            reply = QMessageBox.question(
                self, "Confirm Firmware Flash",
                f"Are you sure you want to flash {len(flash_list)} partition(s) to the connected device?\n\n"
                f"Partitions: {names_str}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        self._start_worker(
            "flash_firmware",
            f"Flashing firmware ({len(flash_list)} partitions)...",
            badge_text="FLASHING...",
            partitions=flash_list,
        )

    def _handle_read_partitions(self, partitions: List[PartitionInfo]):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        if not partitions:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return

        out_dir = QFileDialog.getExistingDirectory(self, "Select Output Directory to Save Partitions")
        if not out_dir:
            return

        self._start_worker(
            "read_partitions",
            f"Reading {len(partitions)} partition(s)...",
            badge_text="READING...",
            partitions=partitions,
            out_dir=out_dir,
        )

    def _handle_write_partition(self, payload):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        if not payload:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return

        tasks = []
        if isinstance(payload, list) and len(payload) > 0 and isinstance(payload[0], dict):
            tasks = payload
        else:
            partitions = payload if isinstance(payload, list) else [payload]
            part_names = [p.name for p in partitions]
            names_str = ", ".join(part_names)
            title = f"Select Image File for [{names_str}]"
            filepath, _ = QFileDialog.getOpenFileName(
                self, title,
                "", "Image Files (*.img *.bin);;All Files (*)"
            )
            if not filepath:
                return
            for p in partitions:
                tasks.append({"partition": p, "part_name": p.name, "file_path": filepath})
                if hasattr(self, "part_table"):
                    self.part_table.set_partition_image(p.name, filepath)

        crit_tasks = [t for t in tasks if t["part_name"].lower() in CRITICAL_PARTITIONS]
        if crit_tasks:
            crit_names = ", ".join([t["part_name"] for t in crit_tasks])
            reply1 = QMessageBox.warning(
                self, "Critical partitions selected",
                f"Your selection includes these critical partitions:\n{crit_names}\n\n"
                "Flashing them can cause permanent IMEI loss, modem failure, or boot loops. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply1 != QMessageBox.Yes:
                return

            reply2 = QMessageBox.critical(
                self, "Final confirmation: Flash critical partitions",
                f"Flash the selected images to {crit_names}?\n\n"
                "This action cannot be undone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply2 != QMessageBox.Yes:
                return
        else:
            if len(tasks) == 1:
                t = tasks[0]
                confirm_msg = (
                    f"Are you sure you want to flash [{os.path.basename(t['file_path'])}] into partition [{t['part_name']}]?"
                )
            else:
                items_str = "\n".join([f"• [{t['part_name']}]: {os.path.basename(t['file_path'])}" for t in tasks])
                confirm_msg = (
                    f"Are you sure you want to flash the following {len(tasks)} partition(s)?\n\n"
                    f"{items_str}"
                )
            reply = QMessageBox.question(
                self, "Confirm Flash Write",
                confirm_msg,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        names_str = ", ".join(t["part_name"] for t in tasks)
        self._start_worker(
            "write_partition",
            f"Flashing [{names_str}]...",
            badge_text="FLASHING...",
            tasks=tasks,
        )

    def _handle_erase_partition(self, partitions):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        if not isinstance(partitions, list):
            partitions = [partitions]

        if not partitions:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return

        part_names = [p.name for p in partitions]
        names_str = ", ".join(part_names)

        is_critical = any(p.name.lower() in CRITICAL_PARTITIONS for p in partitions)
        crit_names = ", ".join([p.name for p in partitions if p.name.lower() in CRITICAL_PARTITIONS])
        if is_critical:
            reply1 = QMessageBox.warning(
                self, "Critical partitions selected",
                f"Your selection includes these critical partitions:\n{crit_names}\n\n"
                "Erasing them can permanently remove IMEI or modem calibration data or make the phone unbootable. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply1 != QMessageBox.Yes:
                return

            reply2 = QMessageBox.critical(
                self, "Final confirmation: Erase critical partitions",
                f"Permanently erase {crit_names}?\n\n"
                "You need an existing backup to recover the erased data.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply2 != QMessageBox.Yes:
                return
        else:
            if len(partitions) == 1:
                confirm_msg = (
                    f"Permanently erase all data in {part_names[0]}?"
                )
            else:
                confirm_msg = (
                    f"Permanently erase all data in these {len(partitions)} partitions?\n\n"
                    f"{names_str}"
                )
            reply = QMessageBox.critical(
                self, "Confirm partition erase",
                confirm_msg,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        self._start_worker(
            "erase_partition",
            f"Erasing [{names_str}]...",
            badge_text="ERASING...",
            part_names=part_names,
        )

    def _quick_format_userdata(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        reply1 = QMessageBox.warning(
            self, "Confirm factory reset",
            "A factory reset erases personal data, installed apps, and device settings "
            "by formatting userdata, metadata, and cache. Continue?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply1 != QMessageBox.Yes:
            return

        reply2 = QMessageBox.critical(
            self, "Final confirmation: Factory reset",
            "Permanently erase user data and reset the phone? This action cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply2 != QMessageBox.Yes:
            return

        self._start_worker(
            "format_userdata",
            "Formatting userdata, metadata & cache (Factory Reset)...",
            badge_text="FORMATTING...",
        )

    def _quick_unlock_bl(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        reply = QMessageBox.warning(
            self, "Confirm bootloader unlock",
            "Unlocking the bootloader erases all user data. Back up your files before continuing.",
            QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Cancel
        )
        if reply != QMessageBox.Ok:
            return

        self._start_worker(
            "unlock_bl",
            "Unlocking bootloader (Instant)...",
            badge_text="UNLOCKING...",
        )

    def _quick_lock_bl(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        reply = QMessageBox.warning(
            self, "Confirm lock-state spoofing",
            "This requires an unlocked bootloader and erases all user data. Back up your files before continuing.",
            QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Cancel
        )
        if reply != QMessageBox.Ok:
            return

        self._start_worker(
            "lock_bl",
            "Spoofing Lock State...",
            badge_text="SPOOFING LOCK...",
        )

    def _quick_erase_frp(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return
        if self._is_worker_busy():
            QMessageBox.warning(
                self, "Operation in progress",
                "Wait for the current operation to finish, then try again."
            )
            return

        reply = QMessageBox.warning(
            self,
            "Confirm FRP Lock Removal",
            "This will erase the frp partition to remove FRP lock from the device. Continue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        self._start_worker(
            "erase_frp",
            "Erasing FRP partition...",
            badge_text="ERASING FRP...",
        )

    def _quick_change_slot(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return
        if self._is_worker_busy():
            QMessageBox.warning(
                self, "Operation in progress",
                "Wait for the current operation to finish, then try again."
            )
            return

        current_slot = getattr(self.engine.device_info, "active_slot", "a") or "a"
        target_slot = "b" if current_slot == "a" else "a"
        reply = QMessageBox.question(
            self,
            "Change Boot Slot",
            f"Switch active boot slot from _{current_slot} to _{target_slot}?\n\n"
            f"Make sure slot _{target_slot} has valid firmware installed before switching. "
            f"PreLoader will automatically sync the boot partition on the next reboot.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        self._start_worker(
            "change_slot",
            f"Changing active boot slot (_{current_slot} -> _{target_slot})...",
            badge_text="SWITCHING SLOT...",
            target_slot=target_slot,
        )

    def _quick_backup_efs(self):
        if not self.engine.is_connected:
            self._show_phone_not_connected()
            return

        out_dir = QFileDialog.getExistingDirectory(self, "Select Directory to Store Critical Partitions Backup")
        if not out_dir:
            return

        efs_names = [
            "nvram", "nvdata", "nvcfg", "protect1", "protect2",
            "proinfo", "persist", "persistbak", "sec1", "seccfg",
            "efuse", "otp", "devinfo", "countrycode",
        ]
        parts_to_backup = [p for p in self.engine.device_info.partitions if p.name.lower() in efs_names]
        if not parts_to_backup:
            QMessageBox.warning(self, "No critical partitions found", "The device partition table contains no partitions for this backup.")
            return

        self._handle_read_partitions(parts_to_backup)

    def _quick_export_gpt(self):
        if not self.engine.device_info.partitions:
            QMessageBox.warning(self, "Partition table unavailable", "Connect your phone in Preloader mode to load its partition table before exporting.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Save GPT Partition Table", "partitions_gold.json", "JSON (*.json);;Text (*.txt)")
        if not out_path:
            return

        try:
            data = [
                {
                    "index": p.index,
                    "name": p.name,
                    "start_sector": p.start_sector,
                    "offset_hex": f"0x{p.offset_bytes:x}",
                    "size_bytes": p.size_bytes,
                    "human_size": p.human_size,
                    "unique_guid": p.unique_guid
                }
                for p in self.engine.device_info.partitions
            ]
            with open(out_path, "w") as f:
                json.dump(data, f, indent=2)
            self._on_log("success", f"GPT Partition Table exported to: {out_path}")
            QMessageBox.information(self, "Exported", f"Successfully exported GPT layout to:\n{out_path}")
        except Exception as e:
            QMessageBox.warning(self, "Could not export partition table", f"The partition table could not be saved.\n\n{e}")

    @Slot(str, str)
    def _on_log(self, level: str, msg: str):
        self.log_terminal.append_log(level, msg)

    def _update_progress_label(self, value: int):
        self.progress_label.setText(f"{max(0, value)}%")

    @Slot(int, int, str)
    def _on_progress(self, current: int, total: int, msg: str):
        if total > 0:
            val = min(100, int((current / total) * 100))
            self.progress_bar.setValue(val)
        if msg:
            self.status_label.setText(msg)

    def _reload_partition_table(self):
        self.part_table.load_partitions(self.engine.device_info.partitions)
        if self.scatter_info:
            scatter_map = {sp.name.lower(): sp.file_path for sp in self.scatter_info.downloadable_partitions}
            self.part_table.apply_scatter_mapping(scatter_map)

    @Slot(bool, str, object)
    def _on_worker_finished(self, success: bool, task_type: str, data: object):
        self._update_connection_ui(self.engine.is_connected, worker_busy=False)
        self.progress_bar.setValue(100 if success else 0)

        if task_type in ("connect", "reconnect"):
            if success:
                info: DeviceInfo = data
                prefix = "Device Reconnected" if task_type == "reconnect" else "Device Connected"
                self._apply_connected_device_info(info, status_prefix=prefix)
                if self._auto_reconnect_enabled:
                    self._link_timer.start()
            else:
                self._auto_reconnect_enabled = False
                self._update_connection_ui(False, worker_busy=False)
                if task_type == "connect":
                    self.status_badge.set_error()
                    self.status_label.setText("Connection failed. Check USB and try again.")
                else:
                    self.status_label.setText("Auto-reconnect stopped.")

        elif task_type == "reboot":
            if not self.engine.is_connected:
                self._reset_device_info_ui()
            if success:
                self.status_label.setText(f"Reboot command sent ({data}).")
            else:
                self.status_label.setText(f"Failed to reboot phone to {data}.")
                QMessageBox.warning(
                    self, "Reboot failed",
                    f"The phone could not reboot to {data}. Check the Console tab for details."
                )

        elif task_type == "flash_firmware":
            if self.engine.is_connected:
                self._reload_partition_table()
            if success:
                self.status_label.setText("Firmware Flashed Successfully!")
                QMessageBox.information(self, "Flash Complete", f"Successfully flashed all {data} partitions from scatter!")
            else:
                self.status_label.setText("Firmware flash failed or aborted.")
                QMessageBox.critical(self, "Firmware flash did not complete", "Check the Console tab for details.")

        elif task_type == "format_userdata":
            if success:
                self.status_label.setText("Factory Reset Completed Successfully!")
                QMessageBox.information(self, "Factory Reset", "Userdata, metadata, and cache partitions have been formatted successfully.")
            else:
                self.status_label.setText("Factory Reset Failed.")
                QMessageBox.warning(self, "Factory reset failed", "Could not complete the factory reset. Check the Console tab for details.")

        elif task_type == "unlock_bl":
            if success:
                self.status_label.setText("Bootloader Unlocked Successfully!")
            else:
                self.status_label.setText("Bootloader Unlock Failed.")
                QMessageBox.warning(self, "Bootloader unlock failed", "Check the Console tab for details.")

        elif task_type == "lock_bl":
            if success:
                self.status_label.setText("Spoof Lock State Completed!")
            else:
                self.status_label.setText("Spoof Lock State Failed.")
                QMessageBox.warning(self, "Could not spoof lock state", "Check the Console tab for details.")

        elif task_type == "erase_frp":
            if success:
                self.status_label.setText("FRP Lock Removed Successfully!")
                QMessageBox.information(
                    self, "FRP Lock Removed",
                    "The frp partition has been erased and FRP lock has been removed."
                )
            else:
                self.status_label.setText("Failed to remove FRP lock.")
                QMessageBox.warning(
                    self, "Could not remove FRP lock",
                    "Failed to erase the frp partition. Check the Console tab for details."
                )

        elif task_type == "change_slot":
            if success and data:
                self._reload_partition_table()
                self.status_label.setText(f"Active boot slot changed to _{data}!")
                QMessageBox.information(
                    self,
                    "Boot Slot Changed",
                    f"Active boot slot successfully changed to _{data} and verified.\n\nReboot the phone to boot from slot _{data}."
                )
            else:
                self.status_label.setText("Failed to change boot slot.")
                QMessageBox.warning(
                    self,
                    "Could not switch boot slots",
                    "Check the Console tab for details."
                )

        elif task_type == "write_partition":
            if self.engine.is_connected:
                self._reload_partition_table()
            if success:
                self.status_label.setText(f"Successfully flashed [{data}]!")
                QMessageBox.information(self, "Flash Success", f"Partition(s) [{data}] flashed successfully!")
            else:
                self.status_label.setText(f"Flashing [{data}] failed or aborted.")
                QMessageBox.critical(self, "Partition flash did not complete", f"Could not finish flashing {data}. Check the Console tab for details.")

        elif task_type == "erase_partition":
            if self.engine.is_connected:
                self._reload_partition_table()
            if success:
                self.status_label.setText(f"Successfully erased [{data}]!")
                QMessageBox.information(self, "Erase Success", f"Partition(s) [{data}] erased successfully!")
            else:
                self.status_label.setText(f"Erasing [{data}] failed or aborted.")
                QMessageBox.critical(self, "Partition erase did not complete", f"Could not finish erasing {data}. Check the Console tab for details.")

        elif task_type == "read_partitions":
            if success:
                self.status_label.setText(f"Partitions read successfully to: {data}")
                QMessageBox.information(self, "Read Success", f"Partitions dumped successfully to:\n{data}")
            else:
                self.status_label.setText("Reading partitions failed or aborted.")
                QMessageBox.critical(self, "Partition read did not complete", "Check the Console tab for details.")

        if task_type not in ("connect", "reconnect", "reboot"):
            if self.engine.is_connected and self._auto_reconnect_enabled:
                if not success and not self.engine.is_link_present():
                    self._on_link_lost()
                else:
                    self._link_timer.start()

        if self._pending_update_paths:
            staging_path, target_path = self._pending_update_paths
            self._pending_update_paths = None
            reply = QMessageBox.question(
                self,
                "Update Ready",
                "The downloaded update is ready to install. Close and launch the new version now?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self._launch_downloaded_update(staging_path, target_path)


    def _copy_logs(self):
        text = self.log_terminal.toPlainText()
        QApplication.clipboard().setText(text)
        self.status_label.setText("Logs copied to clipboard!")

    def _save_logs_to_file(self):
        filepath, _ = QFileDialog.getSaveFileName(self, "Save Logs", "gold_flash_tool.log", "Log Files (*.log *.txt)")
        if filepath:
            with open(filepath, "w") as f:
                f.write(self.log_terminal.toPlainText())
            self.status_label.setText(f"Logs saved to {filepath}")

    def _clear_logs(self):
        self.log_terminal.clear()

    def _check_for_updates(self):
        if self.update_download_dialog is not None:
            self.update_download_dialog.restore_from_background()
            return
        if self.update_thread is not None and self.update_thread.isRunning():
            return
        self.btn_check_updates.setEnabled(False)
        self.btn_check_updates.setText("Checking...")
        self.update_thread = UpdateCheckThread()
        self.update_thread.result_signal.connect(self._on_update_check_done)
        self.update_thread.start()

    @Slot(object, str)
    def _on_update_check_done(self, info: object, error: str):
        self.btn_check_updates.setEnabled(True)
        self.btn_check_updates.setText("Check for updates")
        self.btn_check_updates.setToolTip("")

        if error or info is None:
            QMessageBox.warning(
                self, "Could not check for updates",
                f"Try again later.\n\n{error or 'No error details were provided.'}"
            )
            return

        if not info.is_available:
            QMessageBox.information(
                self, "Check for Updates",
                "You are already on the latest version !"
            )
            return

        avail_dlg = UpdateAvailableDialog(info, parent=self)
        if avail_dlg.exec() != QDialog.Accepted:
            return

        if self.worker is not None and self.worker.isRunning():
            QMessageBox.warning(
                self, "Operation in progress",
                "Wait for the current device operation to finish before installing the update."
            )
            return

        if self.update_download_dialog is not None:
            self.update_download_dialog.restore_from_background()
            return

        staging_path, target_path = get_update_paths(info.asset_name)
        self._update_staging_path = staging_path
        self._update_target_path = target_path

        dl_dlg = UpdateDownloadDialog(info, staging_path, parent=self)
        dl_dlg.progress_percent_signal.connect(self._on_update_progress_percent)
        dl_dlg.minimized_signal.connect(self._on_update_minimized)
        dl_dlg.download_finished.connect(self._on_update_download_finished)
        self.update_download_dialog = dl_dlg
        self.btn_check_updates.setText("Updating... 0%")
        self.btn_check_updates.setToolTip("Click to view update download progress")
        dl_dlg.show()

    @Slot(int)
    def _on_update_progress_percent(self, pct: int):
        if self.update_download_dialog is None:
            return
        if pct >= 0:
            self.btn_check_updates.setText(f"Updating... {pct}%")
        else:
            self.btn_check_updates.setText("Updating...")

    @Slot()
    def _on_update_minimized(self):
        if self.worker is None or not self.worker.isRunning():
            self.status_label.setText("Downloading update in background... Click 'Updating...' to reopen.")

    def _launch_downloaded_update(self, staging_path: str, target_path: str):
        try:
            apply_and_relaunch(staging_path, target_path)
        except Exception as e:
            QMessageBox.critical(
                self, "Could not install update",
                f"The update downloaded successfully. The new version could not be started.\n\n{e}"
            )
            return
        self._quit_for_update()

    @Slot(bool, bool, str)
    def _on_update_download_finished(self, completed: bool, was_cancelled: bool, error_message: str):
        staging_path = self._update_staging_path
        target_path = self._update_target_path
        self.update_download_dialog = None
        self.btn_check_updates.setEnabled(True)
        self.btn_check_updates.setText("Check for updates")
        self.btn_check_updates.setToolTip("")

        if completed:
            if self.worker is not None and self.worker.isRunning():
                self._pending_update_paths = (staging_path, target_path)
                self.log_terminal.append_log(
                    "info",
                    "Update download finished in background. It will prompt to install once the active device operation finishes."
                )
                self.status_label.setText("Update downloaded • Waiting for active device operation to finish")
                return
            self._launch_downloaded_update(staging_path, target_path)
        elif not was_cancelled and error_message:
            QMessageBox.warning(
                self, "Could not download update",
                f"Try downloading the update again.\n\n{error_message}"
            )
        elif was_cancelled and (self.worker is None or not self.worker.isRunning()):
            self.status_label.setText("Update download cancelled.")

    def _quit_for_update(self):
        self._auto_reconnect_enabled = False
        self._link_timer.stop()
        try:
            self.engine.disconnect(mark_cancelled=True)
        except Exception:
            pass
        if self.worker is not None and self.worker.isRunning():
            self.worker.wait(1000)
        if self._link_probe is not None and self._link_probe.isRunning():
            self._link_probe.wait(500)
        self.close()
        QApplication.quit()

    def closeEvent(self, event):
        if self.worker is not None and self.worker.isRunning():
            if self.worker.task_type in ("connect", "reconnect"):
                self._auto_reconnect_enabled = False
                self._link_timer.stop()
                self.engine.cancel()
                self.worker.wait(1000)
            else:
                self.status_label.setText("A device operation is still running. Wait for it to finish before closing.")
                event.ignore()
                return
        self._auto_reconnect_enabled = False
        self._link_timer.stop()
        if self._link_probe is not None and self._link_probe.isRunning():
            self._link_probe.wait(500)
        if self.update_download_dialog is not None:
            try:
                self.update_download_dialog.cancel_and_wait()
            except Exception:
                pass
        self.engine.disconnect()
        super().closeEvent(event)

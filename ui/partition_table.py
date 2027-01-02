import os
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QLineEdit, QPushButton, QLabel, QHeaderView, QAbstractItemView, QMenu,
    QFileDialog, QMessageBox, QStackedWidget
)
from PySide6.QtGui import QColor
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from typing import List, Dict, Optional
from core.device_info import PartitionInfo, format_size
from ui.widgets import M3Card, SelectionHeader

class PartitionTableWidget(QWidget):
    read_requested = Signal(list)
    write_requested = Signal(list)
    erase_requested = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.partitions: List[PartitionInfo] = []
        self.loaded_images: Dict[str, str] = {}
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search partitions…")
        self.search_edit.setAccessibleName("Search partitions by name")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter_table)
        layout.addWidget(self.search_edit)

        self.table = QTableWidget()
        self.table.setColumnCount(8)
        self.selection_header = SelectionHeader(self.table, "Select visible partitions")
        self.table.setHorizontalHeader(self.selection_header)
        self.selection_header.selection_requested.connect(
            lambda select: self._select_all() if select else self._select_none()
        )
        self.table.setHorizontalHeaderLabels([
            "", "#", "Partition", "Byte offset", "Size", "Identifier", "Image file", ""
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setTabKeyNavigation(False)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Fixed)

        self.table.setColumnWidth(0, 34)
        self.table.setColumnWidth(2, 144)
        self.table.setColumnWidth(3, 128)
        self.table.setColumnWidth(4, 92)
        self.table.setColumnWidth(5, 112)

        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        self.results = QStackedWidget()
        self.results.addWidget(self.table)

        empty = M3Card()
        empty.layout.addStretch()
        self.empty_title = QLabel()
        self.empty_title.setProperty("class", "SectionTitle")
        self.empty_title.setAlignment(Qt.AlignCenter)
        empty.add_widget(self.empty_title)
        self.empty_detail = QLabel()
        self.empty_detail.setProperty("class", "Muted")
        self.empty_detail.setWordWrap(True)
        self.empty_detail.setAlignment(Qt.AlignCenter)
        empty.add_widget(self.empty_detail)

        self.btn_clear_search = QPushButton("Clear search")
        self.btn_clear_search.clicked.connect(self.search_edit.clear)
        empty.layout.addWidget(self.btn_clear_search, alignment=Qt.AlignHCenter)
        empty.layout.addStretch()
        self.results.addWidget(empty)
        layout.addWidget(self.results, stretch=1)

        summary = M3Card()
        self.count_label = QLabel()
        self.count_label.setProperty("class", "Muted")
        summary.add_widget(self.count_label)

        self.summary_label = QLabel()
        self.summary_label.setProperty("class", "SectionTitle")
        self.summary_label.setWordWrap(True)
        summary.add_widget(self.summary_label)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(10)
        action_bar.addStretch()

        self.btn_read = QPushButton("Read selected")
        self.btn_read.clicked.connect(self._on_read_clicked)
        action_bar.addWidget(self.btn_read)

        self.btn_write = QPushButton("Flash selected")
        self.btn_write.clicked.connect(self._on_write_clicked)
        action_bar.addWidget(self.btn_write)

        self.btn_erase = QPushButton("Erase selected")
        self.btn_erase.clicked.connect(self._on_erase_clicked)
        action_bar.addWidget(self.btn_erase)

        buttons = (self.btn_read, self.btn_write, self.btn_erase)
        button_width = max(button.sizeHint().width() for button in buttons)
        for button in buttons:
            button.setFixedWidth(button_width)

        summary.add_layout(action_bar)
        layout.addWidget(summary)

        self.table.itemChanged.connect(self._update_summary)
        self._filter_table("")

    def load_partitions(self, partitions: List[PartitionInfo]):
        browse_column_width = 78
        with QSignalBlocker(self.table):
            self.partitions = partitions
            self.table.setRowCount(len(partitions))

            for row, part in enumerate(partitions):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                chk_item.setCheckState(Qt.Unchecked)
                self.table.setItem(row, 0, chk_item)

                idx_item = QTableWidgetItem(str(part.index))
                idx_item.setTextAlignment(Qt.AlignCenter)
                idx_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 1, idx_item)

                name_item = QTableWidgetItem(part.name)
                name_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 2, name_item)

                if part.is_logical and part.size_bytes == 0:
                    off_item = QTableWidgetItem("Unallocated (super)")
                    off_item.setToolTip("Allocated inside super automatically when flashed")
                    off_item.setForeground(QColor("#8C8C8C"))
                else:
                    offset_hex = f"0x{part.offset_bytes:012x}"
                    off_item = QTableWidgetItem(offset_hex)
                    off_item.setToolTip(offset_hex)
                off_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 3, off_item)

                size_item = QTableWidgetItem(part.human_size)
                if part.is_logical and part.size_bytes == 0:
                    size_item.setForeground(QColor("#8C8C8C"))
                size_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 4, size_item)

                guid_str = part.unique_guid or part.type_guid or "-"
                if part.name.lower() in ["preloader", "preloader_a"]:
                    guid_str = "UFS_BOOT1_LUN1"
                elif part.name.lower() == "preloader_b":
                    guid_str = "UFS_BOOT2_LUN2"
                guid_item = QTableWidgetItem(guid_str)
                guid_item.setToolTip(guid_str)
                if part.is_logical:
                    guid_item.setForeground(QColor("#8EC5FF"))
                guid_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 5, guid_item)

                pname_low = part.name.lower()
                img_path = self.loaded_images.get(pname_low)
                self._set_image_cell(row, part.name, img_path if (img_path and os.path.exists(img_path)) else None)

                btn_select = QPushButton("Browse…")
                btn_select.setAccessibleName(f"Browse for an image for {part.name}")
                btn_select.setCursor(Qt.PointingHandCursor)
                btn_select.setStyleSheet("""
                    QPushButton {
                        background-color: #181818;
                        color: #F2F2F2;
                        border: 1px solid #444444;
                        border-radius: 4px;
                        padding: 2px 8px;
                        font-size: 11px;
                        font-weight: bold;
                    }
                    QPushButton:hover, QPushButton:focus {
                        background-color: #242424;
                        border-color: #F2F2F2;
                        color: #FFFFFF;
                    }
                    QPushButton:pressed {
                        background-color: #F2F2F2;
                        color: #101010;
                    }
                """)
                btn_select.clicked.connect(lambda _, r=row, p=part: self._on_select_image_for_row(r, p))
                self.table.setCellWidget(row, 7, btn_select)
                # The table style insets cell widgets by 10 px on each side.
                browse_column_width = max(browse_column_width, btn_select.sizeHint().width() + 20)
            self.table.setColumnWidth(7, browse_column_width)
        self._filter_table(self.search_edit.text())

    def _on_select_image_for_row(self, row: int, part: PartitionInfo):
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            f"Select Image for [{part.name}]",
            "",
            "Image Files (*.img *.bin);;All Files (*)"
        )
        if filepath:
            self.set_partition_image(part.name, filepath, row=row)
            chk_item = self.table.item(row, 0)
            if chk_item and (chk_item.flags() & Qt.ItemIsEnabled):
                chk_item.setCheckState(Qt.Checked)

    def _set_image_cell(self, row: int, part_name: str, filepath: Optional[str]):
        if not (0 <= row < self.table.rowCount()):
            return
        if filepath and os.path.exists(filepath):
            base_item = QTableWidgetItem("")
            base_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 6, base_item)

            cell = QWidget()
            cell.setStyleSheet("background: transparent; border: none;")
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(6, 0, 4, 0)
            cell_layout.setSpacing(6)

            lbl = QLabel(os.path.basename(filepath))
            lbl.setToolTip(filepath)
            lbl.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
            lbl.setStyleSheet("color: #F2F2F2; background: transparent; border: none;")
            cell_layout.addWidget(lbl, stretch=1)

            btn_clear = QPushButton("×")
            btn_clear.setFixedSize(20, 20)
            btn_clear.setCursor(Qt.PointingHandCursor)
            btn_clear.setToolTip(f"Unload image from {part_name}")
            btn_clear.setAccessibleName(f"Unload image for {part_name}")
            btn_clear.setStyleSheet("""
                QPushButton {
                    background-color: transparent;
                    color: #9A9A9A;
                    border: 1px solid transparent;
                    border-radius: 10px;
                    padding: 0px;
                    font-size: 13px;
                    font-weight: 700;
                }
                QPushButton:hover, QPushButton:focus {
                    background-color: #2B1C1C;
                    border-color: #693636;
                    color: #FF8F8F;
                }
                QPushButton:pressed {
                    background-color: #3D2222;
                    color: #FFFFFF;
                }
            """)
            btn_clear.clicked.connect(lambda _, r=row, pname=part_name: self.clear_partition_image(pname, row=r))
            cell_layout.addWidget(btn_clear)

            self.table.setCellWidget(row, 6, cell)
        else:
            self.table.removeCellWidget(row, 6)
            img_item = QTableWidgetItem("None")
            img_item.setTextAlignment(Qt.AlignCenter)
            img_item.setForeground(QColor("#8C8C8C"))
            img_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 6, img_item)

    def clear_partition_image(self, part_name: str, row: int = -1):
        pname_low = part_name.lower()
        self.loaded_images.pop(pname_low, None)

        if row < 0:
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 2)
                if item and item.text().lower() == pname_low:
                    row = r
                    break

        if 0 <= row < self.table.rowCount():
            with QSignalBlocker(self.table):
                self._set_image_cell(row, part_name, None)
                chk_item = self.table.item(row, 0)
                if chk_item and (chk_item.flags() & Qt.ItemIsEnabled):
                    chk_item.setCheckState(Qt.Unchecked)
            self._update_summary()

    def set_partition_image(self, part_name: str, filepath: str, row: int = -1):
        if not filepath:
            return
        pname_low = part_name.lower()
        self.loaded_images[pname_low] = filepath

        if row < 0:
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 2)
                if item and item.text().lower() == pname_low:
                    row = r
                    break

        if 0 <= row < self.table.rowCount():
            self._set_image_cell(row, part_name, filepath)
            if not self.table.signalsBlocked():
                self._update_summary()

    def apply_scatter_mapping(self, scatter_dict: Dict[str, str]):
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                name_item = self.table.item(row, 2)
                chk_item = self.table.item(row, 0)
                if not name_item or not chk_item:
                    continue

                pname = name_item.text().lower()
                pname_base = pname[:-2] if pname.endswith(("_a", "_b")) else pname

                matched_path = scatter_dict.get(pname) or scatter_dict.get(pname_base)
                if matched_path and os.path.exists(matched_path):
                    self.set_partition_image(pname, matched_path, row=row)
                # Scatter entries preselect rows without restricting manual selection.
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                matched = pname in scatter_dict or pname_base in scatter_dict
                chk_item.setCheckState(Qt.Checked if matched else Qt.Unchecked)
        self._update_summary()

    def reset_scatter_mapping(self):
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                chk_item = self.table.item(row, 0)
                if chk_item:
                    chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                    chk_item.setCheckState(Qt.Unchecked)
        self._update_summary()

    def _filter_table(self, query: str):
        query = query.strip().lower()
        visible = 0
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 2)
            show = bool(name_item and query in name_item.text().lower())
            self.table.setRowHidden(row, not show)
            visible += int(show)

        loaded = self.table.rowCount()
        self.count_label.setText(f"{visible} of {loaded} partitions shown")
        self.results.setCurrentIndex(0 if visible else 1)
        self.empty_title.setText("No matching partitions" if loaded else "No partitions loaded")
        self.empty_detail.setText(
            "Try a different partition name." if loaded
            else "Connect a phone to load its partition table."
        )
        self.btn_clear_search.setVisible(bool(query))
        self._update_summary()

    def _update_summary(self):
        selected = self.get_selected_partitions()
        eligible = selected_visible = hidden = 0
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if not item:
                continue
            checked = item.checkState() == Qt.Checked
            if self.table.isRowHidden(row):
                hidden += int(checked)
            elif item.flags() & Qt.ItemIsEnabled:
                eligible += 1
                selected_visible += int(checked)
        self.selection_header.update_selection(len(selected), eligible, selected_visible)
        assigned = sum(part.name.lower() in self.loaded_images for part in selected)
        size = format_size(sum(part.size_bytes for part in selected))
        count = f"{len(selected)} selected"
        if hidden:
            count += f" ({hidden} hidden by search)"
        self.summary_label.setText(f"{count}  ·  {size} total  ·  {assigned} with images")
        for button in (self.btn_read, self.btn_write, self.btn_erase):
            button.setEnabled(bool(selected))

    def _select_all(self):
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                if not self.table.isRowHidden(row):
                    item = self.table.item(row, 0)
                    if item and (item.flags() & Qt.ItemIsEnabled):
                        item.setCheckState(Qt.Checked)
        self._update_summary()

    def _select_none(self):
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and (item.flags() & Qt.ItemIsEnabled):
                    item.setCheckState(Qt.Unchecked)
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self._update_summary()

    def get_selected_partitions(self) -> List[PartitionInfo]:
        selected = []
        for row in range(self.table.rowCount()):
            chk_item = self.table.item(row, 0)
            if chk_item and chk_item.checkState() == Qt.Checked:
                if row < len(self.partitions):
                    selected.append(self.partitions[row])
        return selected

    def _on_read_clicked(self):
        sel = self.get_selected_partitions()
        if not sel:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return
        self.read_requested.emit(sel)

    def _on_write_clicked(self):
        sel = self.get_selected_partitions()
        if not sel:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return

        for p in sel:
            p_low = p.name.lower()
            if p_low not in self.loaded_images or not os.path.exists(self.loaded_images[p_low]):
                base = p_low[:-2] if p_low.endswith(("_a", "_b")) else p_low
                alt_slot = f"{base}_b" if p_low.endswith("_a") else (f"{base}_a" if p_low.endswith("_b") else None)
                if alt_slot and alt_slot in self.loaded_images and os.path.exists(self.loaded_images[alt_slot]):
                    self.set_partition_image(p.name, self.loaded_images[alt_slot])

        missing = [
            p for p in sel
            if p.name.lower() not in self.loaded_images or not os.path.exists(self.loaded_images[p.name.lower()])
        ]

        handled_bases = set()
        for p in missing:
            p_low = p.name.lower()
            base = p_low[:-2] if p_low.endswith(("_a", "_b")) else p_low
            if base in handled_bases:
                continue
            handled_bases.add(base)

            related = [
                x for x in missing
                if (x.name.lower()[:-2] if x.name.lower().endswith(("_a", "_b")) else x.name.lower()) == base
            ]
            r_names = ", ".join([x.name for x in related])
            prompt_title = f"Select Image for [{r_names}]"

            filepath, _ = QFileDialog.getOpenFileName(
                self,
                prompt_title,
                "",
                "Image Files (*.img *.bin);;All Files (*)"
            )
            if not filepath:
                return

            for x in related:
                self.set_partition_image(x.name, filepath)

        tasks = [
            {"partition": p, "part_name": p.name, "file_path": self.loaded_images[p.name.lower()]}
            for p in sel
        ]
        self.write_requested.emit(tasks)

    def _on_erase_clicked(self):
        sel = self.get_selected_partitions()
        if not sel:
            QMessageBox.warning(self, "No partitions selected", "Select at least one partition, then try again.")
            return
        self.erase_requested.emit(sel)

    def _show_context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.partitions):
            return
        part = self.partitions[row]
        has_img = part.name.lower() in self.loaded_images

        menu = QMenu(self)
        read_act = menu.addAction(f"📥 Read '{part.name}'")
        write_act = menu.addAction(f"📤 Flash image to '{part.name}'...")
        clear_act = menu.addAction(f"✕ Unload image from '{part.name}'") if has_img else None
        erase_act = menu.addAction(f"🗑️ Erase '{part.name}'")

        action = menu.exec(self.table.viewport().mapToGlobal(pos))
        if action == read_act:
            self.read_requested.emit([part])
        elif clear_act is not None and action == clear_act:
            self.clear_partition_image(part.name, row=row)
        elif action == write_act:
            p_low = part.name.lower()
            filepath = self.loaded_images.get(p_low)
            if not filepath or not os.path.exists(filepath):
                filepath, _ = QFileDialog.getOpenFileName(
                    self, f"Select Image for [{part.name}]", "", "Image Files (*.img *.bin);;All Files (*)"
                )
                if filepath:
                    self.set_partition_image(part.name, filepath, row=row)
            if filepath and os.path.exists(filepath):
                self.write_requested.emit([{"partition": part, "part_name": part.name, "file_path": filepath}])
        elif action == erase_act:
            self.erase_requested.emit([part])

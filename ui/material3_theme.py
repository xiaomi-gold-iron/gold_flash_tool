M3_PALETTE = {
    "primary": "#F2F2F2",
    "on_primary": "#101010",
    "primary_hover": "#FFFFFF",
    "primary_container": "#252525",
    "on_primary_container": "#FAFAFA",
    "surface": "#000000",
    "surface_card": "#101010",
    "surface_high": "#181818",
    "surface_highest": "#242424",
    "outline": "#303030",
    "outline_light": "#555555",
    "text_primary": "#F2F2F2",
    "text_secondary": "#B8B8B8",
    "text_tertiary": "#8C8C8C",
    "success": "#F2F2F2",
    "warning": "#D0D0D0",
    "error": "#FFFFFF",
    "info": "#DADADA",
}

MATERIAL3_STYLE = f"""
QMainWindow {{
    background-color: {M3_PALETTE["surface"]};
    color: {M3_PALETTE["text_primary"]};
}}

QWidget {{
    font-family: "Segoe UI", "Inter", "Noto Sans", sans-serif;
    color: {M3_PALETTE["text_primary"]};
}}

QFrame#HeaderFrame, QFrame#FooterFrame {{
    background: {M3_PALETTE["surface_card"]};
}}

QFrame#HeaderFrame {{
    border-bottom: 1px solid {M3_PALETTE["outline"]};
}}

QFrame#FooterFrame {{
    border-top: 1px solid {M3_PALETTE["outline"]};
}}

QLabel#AppTitle {{
    font-size: 21px;
    font-weight: 700;
}}

QLabel.Muted {{
    color: {M3_PALETTE["text_secondary"]};
    font-size: 13px;
}}

QLabel.SectionTitle {{
    font-size: 16px;
    font-weight: 700;
}}

QLabel#ActiveSlotBadge {{
    color: {M3_PALETTE["on_primary"]};
    background: {M3_PALETTE["primary"]};
    border: 1px solid {M3_PALETTE["primary"]};
    border-radius: 8px;
    font-size: 14px;
    font-weight: 700;
}}

QLabel#ActiveSlotBadge:disabled {{
    color: {M3_PALETTE["text_secondary"]};
    background: {M3_PALETTE["surface_high"]};
    border-color: {M3_PALETTE["outline"]};
}}

QFrame#M3CardFrame, QFrame#ActionCardFrame {{
    background: {M3_PALETTE["surface_card"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 12px;
}}

QFrame#M3CardFrame.ConnectionCard {{
    background: {M3_PALETTE["surface_card"]};
    border-color: {M3_PALETTE["outline_light"]};
}}

QLabel#ConnectionMode {{
    color: {M3_PALETTE["primary"]};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 2px;
}}

QLabel#ConnectionTitle {{
    font-size: 29px;
    font-weight: 700;
}}

QFrame#Sidebar {{
    background: #080808;
    border-right: 1px solid {M3_PALETTE["outline"]};
}}

QLabel#NavigationLabel, QLabel#NavigationHint {{
    color: {M3_PALETTE["text_secondary"]};
    padding: 0 6px;
    font-size: 11px;
}}

QLabel#NavigationLabel {{
    font-weight: 700;
    letter-spacing: 1px;
}}

QLabel.PageTitle {{
    font-size: 23px;
    font-weight: 700;
}}

QListWidget#SectionNavigation {{
    background: transparent;
    border: none;
    outline: none;
    font-size: 13px;
    font-weight: 600;
}}

QListWidget#SectionNavigation::item {{
    color: {M3_PALETTE["text_secondary"]};
    border: 1px solid transparent;
    border-left: 3px solid transparent;
    border-radius: 6px;
    padding: 9px 10px;
}}

QListWidget#SectionNavigation::item:hover {{
    background: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
}}

QListWidget#SectionNavigation::item:selected {{
    background: {M3_PALETTE["primary_container"]};
    color: {M3_PALETTE["on_primary_container"]};
    border-left-color: {M3_PALETTE["primary"]};
}}

QListWidget#SectionNavigation::item:selected:active:focus {{
    border-color: {M3_PALETTE["primary"]};
}}

/* Buttons */
QPushButton {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
    font-size: 13px;
}}

QPushButton:hover {{
    background-color: {M3_PALETTE["surface_highest"]};
    border-color: {M3_PALETTE["primary"]};
}}

QPushButton:focus, QTableWidget:focus, QPlainTextEdit:focus {{
    border-color: {M3_PALETTE["primary"]};
}}

QPushButton:pressed {{
    background-color: {M3_PALETTE["primary_container"]};
}}

QPushButton:disabled {{
    background-color: #111111;
    color: {M3_PALETTE["text_tertiary"]};
    border-color: {M3_PALETTE["outline"]};
}}

QPushButton#QuickRebootButton {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline_light"]};
    border-radius: 12px;
    padding: 4px 12px;
    font-weight: 700;
    font-size: 11px;
}}

QPushButton#QuickRebootButton:hover {{
    background-color: {M3_PALETTE["surface_highest"]};
    border-color: {M3_PALETTE["primary"]};
}}

QPushButton#QuickRebootButton:disabled {{
    background-color: #121212;
    color: {M3_PALETTE["text_tertiary"]};
    border-color: {M3_PALETTE["outline"]};
}}

/* Primary action */
QPushButton.PrimaryButton {{
    background-color: {M3_PALETTE["primary"]};
    color: {M3_PALETTE["on_primary"]};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 10px 24px;
    font-weight: 700;
    font-size: 13px;
}}

QPushButton.PrimaryButton:hover {{
    background-color: {M3_PALETTE["primary_hover"]};
}}

QPushButton.PrimaryButton:focus {{
    border: 2px dashed {M3_PALETTE["on_primary"]};
}}

QPushButton.PrimaryButton:pressed {{
    background-color: #CCCCCC;
}}

QPushButton.PrimaryButton:disabled {{
    background-color: #222222;
    color: #999999;
}}

/* Danger Button */
QCheckBox {{
    border: 1px solid transparent;
    border-radius: 4px;
}}

QCheckBox:focus {{
    border-color: {M3_PALETTE["primary"]};
}}

QCheckBox::indicator, QTableView::indicator {{
    width: 12px;
    height: 12px;
    border: 1px solid {M3_PALETTE["text_tertiary"]};
    border-radius: 3px;
    background: {M3_PALETTE["surface"]};
}}

QCheckBox::indicator:checked, QTableView::indicator:checked {{
    background: {M3_PALETTE["primary"]};
    border-color: {M3_PALETTE["primary"]};
}}

QCheckBox#TableSelectionCheckbox {{
    spacing: 0;
    padding: 2px;
    border-radius: 5px;
}}

QCheckBox#TableSelectionCheckbox::indicator:indeterminate {{
    background: {M3_PALETTE["outline_light"]};
    border-color: {M3_PALETTE["text_primary"]};
}}

QCheckBox::indicator:disabled, QTableView::indicator:disabled {{
    border-color: {M3_PALETTE["outline_light"]};
}}

QCheckBox::indicator:checked:disabled, QTableView::indicator:checked:disabled {{
    background: {M3_PALETTE["outline_light"]};
}}

/* Input Fields */
QLineEdit {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 8px;
    padding: 8px 14px;
    font-size: 13px;
    selection-background-color: {M3_PALETTE["primary"]};
    selection-color: {M3_PALETTE["on_primary"]};
}}

QComboBox {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 7px;
    padding: 4px 10px;
    font-size: 12px;
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QComboBox:focus {{
    border-color: {M3_PALETTE["primary"]};
}}

QComboBox:disabled {{
    color: {M3_PALETTE["text_tertiary"]};
}}

QComboBox QAbstractItemView {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    selection-background-color: {M3_PALETTE["surface_highest"]};
    selection-color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
}}

QLineEdit:focus {{
    border: 2px solid {M3_PALETTE["primary"]};
    background-color: {M3_PALETTE["surface_highest"]};
}}

/* Table Widget */
QTableWidget, QTableView {{
    background-color: {M3_PALETTE["surface_card"]};
    alternate-background-color: {M3_PALETTE["surface_high"]};
    gridline-color: {M3_PALETTE["outline"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 10px;
    selection-background-color: #333333;
    selection-color: {M3_PALETTE["primary"]};
    font-size: 12px;
}}

QTableWidget::item, QTableView::item {{
    background-color: {M3_PALETTE["surface_card"]};
    color: {M3_PALETTE["text_primary"]};
    padding: 6px 10px;
    border: none;
    border-bottom: 1px solid #202020;
}}

QTableWidget::item:alternate, QTableView::item:alternate {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
}}

QTableWidget::item:disabled {{
    color: {M3_PALETTE["text_tertiary"]};
    background-color: {M3_PALETTE["surface_card"]};
}}

QTableWidget::item:selected {{
    background-color: #333333;
    color: {M3_PALETTE["primary"]};
}}

QHeaderView::section {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_secondary"]};
    padding: 8px 10px;
    border: none;
    border-bottom: 2px solid {M3_PALETTE["outline"]};
    border-right: 1px solid {M3_PALETTE["outline"]};
    font-weight: 600;
    font-size: 12px;
    text-transform: uppercase;
}}

/* Console / Log Terminal */
QPlainTextEdit, QTextEdit {{
    background-color: {M3_PALETTE["surface"]};
    color: {M3_PALETTE["text_secondary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 8px;
    font-family: "JetBrains Mono", "Fira Code", "Courier New", monospace;
    font-size: 12px;
    padding: 10px;
    line-height: 1.4;
}}

QProgressBar#TransferProgress {{
    background: {M3_PALETTE["surface_highest"]};
    border: none;
    border-radius: 3px;
}}

QProgressBar#TransferProgress::chunk {{
    background: {M3_PALETTE["primary"]};
    border-radius: 3px;
}}

/* ScrollBars */
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 0;
}}

QScrollBar::handle:vertical {{
    background: {M3_PALETTE["outline"]};
    min-height: 24px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical:hover {{
    background: {M3_PALETTE["primary"]};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0;
}}

QScrollBar::handle:horizontal {{
    background: {M3_PALETTE["outline"]};
    min-width: 24px;
    border-radius: 4px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {M3_PALETTE["primary"]};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

/* Tooltips */
QToolTip {{
    background-color: {M3_PALETTE["surface_highest"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline_light"]};
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 12px;
}}

/* Dialogs & Message Boxes (Material 3 Dark Theme) */
QDialog, QMessageBox {{
    background-color: {M3_PALETTE["surface_card"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
}}

QDialog QLabel, QMessageBox QLabel {{
    color: {M3_PALETTE["text_primary"]};
    background-color: transparent;
    font-size: 13px;
    font-weight: 500;
}}

QDialog QPushButton, QMessageBox QPushButton {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline"]};
    border-radius: 6px;
    padding: 6px 18px;
    min-width: 80px;
    font-size: 12px;
    font-weight: 600;
}}

QDialog QPushButton:hover, QMessageBox QPushButton:hover {{
    background-color: {M3_PALETTE["primary"]};
    color: {M3_PALETTE["on_primary"]};
    border-color: {M3_PALETTE["primary"]};
}}

/* Popup Menus */
QMenu {{
    background-color: {M3_PALETTE["surface_high"]};
    color: {M3_PALETTE["text_primary"]};
    border: 1px solid {M3_PALETTE["outline_light"]};
    border-radius: 8px;
    padding: 4px;
}}

QMenu::item {{
    padding: 8px 16px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 600;
    color: {M3_PALETTE["text_primary"]};
    background-color: transparent;
}}

QMenu::item:selected {{
    background-color: {M3_PALETTE["primary_container"]};
    color: {M3_PALETTE["primary"]};
}}

QMenu::item:disabled {{
    color: {M3_PALETTE["text_tertiary"]};
}}

"""

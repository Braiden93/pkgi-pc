"""Modern PlayStation Obsidian + Cobalt dark theme for PySide6."""

from __future__ import annotations

from pathlib import Path

_ASSETS = Path(__file__).resolve().parent / "assets"
_CHEVRON_DOWN = (_ASSETS / "chevron-down.svg").as_posix()
_CHEVRON_UP = (_ASSETS / "chevron-up.svg").as_posix()
_CHECK_ICON = (_ASSETS / "check.svg").as_posix()

DARK_STYLESHEET = (
    """
/* ==================== Base & Typography ==================== */
QMainWindow, QDialog {
    background-color: #090c10;
    color: #e6edf7;
    font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #e6edf7;
}

QLabel {
    background: transparent;
}

QLabel#pageTitle {
    font-size: 20px;
    font-weight: 700;
    color: #f8fafc;
}

QLabel#pageSubtitle {
    font-size: 12px;
    color: #94a3b8;
}

QLabel#sectionTitle {
    font-size: 13px;
    font-weight: 700;
    color: #e2e8f0;
}

QLabel#mutedLabel {
    color: #94a3b8;
    font-size: 12px;
}

QLabel#monoLabel {
    font-family: "JetBrains Mono", "Cascadia Code", "Fira Code", monospace;
    font-size: 12px;
    color: #7dd3fc;
}

QLabel#countPill {
    background-color: #141c29;
    border: 1px solid #24334a;
    border-radius: 10px;
    padding: 2px 10px;
    color: #cbd5e1;
    font-size: 11px;
    font-weight: 600;
}

QLabel#modePillRemote {
    background-color: #0f2942;
    border: 1px solid #2563eb;
    border-radius: 10px;
    padding: 3px 10px;
    color: #7dd3fc;
    font-size: 11px;
    font-weight: 600;
}

QLabel#modePillLocal {
    background-color: #161f2e;
    border: 1px solid #2c3b54;
    border-radius: 10px;
    padding: 3px 10px;
    color: #cbd5e1;
    font-size: 11px;
    font-weight: 600;
}

QLabel#noticeBanner {
    background-color: #0f2238;
    border: 1px solid #1e3a5f;
    border-radius: 8px;
    padding: 8px 12px;
    color: #93c5fd;
    font-size: 12px;
}

/* ==================== Sidebar Rail ==================== */
QFrame#sidebar {
    background-color: #0d1117;
    border-right: 1px solid #1b2230;
}

QLabel#brandTitle {
    font-size: 15px;
    font-weight: 800;
    color: #f8fafc;
    letter-spacing: 0.3px;
}

QLabel#brandVersion {
    font-size: 11px;
    color: #8b9bb4;
    font-weight: 600;
}

QFrame#sidebarDivider {
    background-color: #1b2230;
    max-height: 1px;
    min-height: 1px;
}

QPushButton#navBtn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    color: #9fb0c7;
    font-size: 13px;
    font-weight: 600;
    text-align: left;
    padding: 9px 12px;
}

QPushButton#navBtn:hover {
    background-color: #141b26;
    color: #f1f5f9;
}

QPushButton#navBtn:checked {
    background-color: #15233b;
    border: 1px solid #254780;
    color: #ffffff;
}

/* ==================== Cards & Containers ==================== */
QFrame#card {
    background-color: #11161f;
    border: 1px solid #1e293b;
    border-radius: 10px;
}

QFrame#backendCard {
    background-color: #111722;
    border: 1px solid #223047;
    border-radius: 10px;
}

QFrame#footerBar {
    background-color: #0d1117;
    border-top: 1px solid #1b2230;
}

QFrame#segmentedContainer {
    background-color: #090c12;
    border: 1px solid #25334a;
    border-radius: 7px;
    padding: 2px;
}

/* ==================== Segmented & Filter Pills ==================== */
QPushButton#segBtn {
    background-color: transparent;
    border: none;
    border-radius: 5px;
    color: #94a3b8;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#segBtn:hover {
    color: #f1f5f9;
}

QPushButton#segBtn:checked {
    background-color: #1e3a6e;
    color: #ffffff;
}

QPushButton#filterPill {
    background-color: #0d121b;
    border: 1px solid #25334a;
    border-radius: 13px;
    color: #94a3b8;
    padding: 3px 11px;
    font-size: 11px;
    font-weight: 600;
    min-height: 20px;
}

QPushButton#filterPill:hover {
    border-color: #3b537a;
    color: #e2e8f0;
}

QPushButton#filterPill:checked {
    background-color: #162b4d;
    border: 1px solid #3b82f6;
    color: #dbeafe;
}

/* ==================== Inputs ==================== */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {
    background-color: #0a0d13;
    color: #edf2fa;
    border: 1px solid #253247;
    border-radius: 7px;
    padding: 6px 10px;
    selection-background-color: #2563eb;
    min-height: 20px;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border: 1px solid #3b82f6;
    background-color: #0c1018;
}

QLineEdit:read-only {
    background-color: #0c1017;
    color: #cbd5e1;
}

QComboBox {
    padding-right: 26px;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
}

QComboBox::down-arrow {
    image: url(__CHEVRON_DOWN__);
    width: 12px;
    height: 12px;
}

QComboBox QAbstractItemView {
    background-color: #11161f;
    color: #e6edf7;
    border: 1px solid #26344b;
    border-radius: 6px;
    selection-background-color: #1e3a6e;
    selection-color: #ffffff;
    outline: 0;
    padding: 4px;
}

QSpinBox {
    padding-right: 20px;
}

QSpinBox::up-button, QSpinBox::down-button {
    background-color: #141b26;
    border: none;
    border-left: 1px solid #222d40;
    width: 18px;
}

QSpinBox::up-button {
    border-top-right-radius: 6px;
}

QSpinBox::down-button {
    border-bottom-right-radius: 6px;
}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background-color: #1f2b3d;
}

QSpinBox::up-arrow {
    image: url(__CHEVRON_UP__);
    width: 9px;
    height: 9px;
}

QSpinBox::down-arrow {
    image: url(__CHEVRON_DOWN__);
    width: 9px;
    height: 9px;
}

/* ==================== Buttons ==================== */
QPushButton {
    background-color: #161d2b;
    color: #dbe6f5;
    border: 1px solid #27344a;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
    min-height: 18px;
}

QPushButton:hover {
    background-color: #1e283b;
    border-color: #3c5275;
    color: #ffffff;
}

QPushButton:pressed {
    background-color: #121824;
}

QPushButton:disabled {
    background-color: #11151e;
    color: #5b6980;
    border-color: #1b2230;
}

QPushButton#primaryButton {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
}

QPushButton#primaryButton:hover {
    background-color: #3b82f6;
    border-color: #60a5fa;
}

QPushButton#primaryButton:pressed {
    background-color: #1d4ed8;
}

QPushButton#primaryButton:disabled {
    background-color: #172542;
    border-color: #1e3054;
    color: #64748b;
}

QPushButton#dangerButton {
    background-color: #45161d;
    border: 1px solid #8c2329;
    color: #fecaca;
}

QPushButton#dangerButton:hover {
    background-color: #661b25;
    border-color: #dc2626;
    color: #ffffff;
}

QPushButton#dangerButton:disabled {
    background-color: #1c1317;
    border-color: #331d23;
    color: #7c5c62;
}

QPushButton#ghostButton {
    background-color: transparent;
    border: 1px solid #243045;
    color: #cbd5e1;
    padding: 6px 12px;
}

QPushButton#ghostButton:hover {
    background-color: #141b26;
    border-color: #3a4c6b;
    color: #ffffff;
}

/* ==================== Tables (Zero Corner Bleed) ==================== */
QAbstractScrollArea {
    background-color: #0e131b;
}

QTableView, QTableWidget {
    background-color: #0e131b;
    alternate-background-color: #121926;
    gridline-color: transparent;
    border: 1px solid #1e293b;
    border-radius: 6px;
    selection-background-color: #172d52;
    selection-color: #ffffff;
    outline: 0;
}

QTableView::item, QTableWidget::item {
    padding: 6px 10px;
    border-bottom: 1px solid #161f2e;
}

QTableView::item:selected, QTableWidget::item:selected {
    background-color: #172d52;
    color: #ffffff;
}

QHeaderView {
    background-color: #131a26;
    border: none;
}

QHeaderView::section {
    background-color: #131a26;
    color: #94a3b8;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid #1f2b3f;
    font-size: 12px;
    font-weight: 700;
}

QTableCornerButton::section {
    background-color: #131a26;
    border: none;
}

/* ==================== Progress Bars ==================== */
QProgressBar {
    background-color: #0a0d13;
    border: 1px solid #233047;
    border-radius: 5px;
    text-align: center;
    color: #e2e8f0;
    font-size: 11px;
    font-weight: 600;
    min-height: 16px;
    max-height: 18px;
}

QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2563eb, stop:1 #38bdf8);
    border-radius: 4px;
}

/* ==================== Checkboxes, Menus, ScrollAreas ==================== */
QCheckBox {
    spacing: 8px;
    color: #dbe6f5;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #364761;
    background-color: #0a0d13;
}

QCheckBox::indicator:hover {
    border-color: #3b82f6;
}

QCheckBox::indicator:checked {
    background-color: #2563eb;
    border-color: #3b82f6;
    image: url(__CHECK_ICON__);
}

QMenu {
    background-color: #11161f;
    border: 1px solid #26344b;
    border-radius: 8px;
    padding: 5px;
}

QMenu::item {
    padding: 7px 16px;
    border-radius: 5px;
    color: #e2e8f0;
}

QMenu::item:selected {
    background-color: #1d3661;
    color: #ffffff;
}

QMenu::separator {
    height: 1px;
    background: #1e293b;
    margin: 4px 8px;
}

QScrollArea {
    background: transparent;
    border: none;
}

QScrollArea > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px 0;
}

QScrollBar::handle:vertical {
    background: #27364f;
    border-radius: 4px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #3b5278;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0;
}

QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0 2px;
}

QScrollBar::handle:horizontal {
    background: #27364f;
    border-radius: 4px;
    min-width: 28px;
}

QScrollBar::handle:horizontal:hover {
    background: #3b5278;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0;
}

QToolTip {
    background-color: #131b29;
    color: #f1f5f9;
    border: 1px solid #2b3d5c;
    border-radius: 6px;
    padding: 6px 9px;
}
"""
    .replace("__CHEVRON_DOWN__", _CHEVRON_DOWN)
    .replace("__CHEVRON_UP__", _CHEVRON_UP)
    .replace("__CHECK_ICON__", _CHECK_ICON)
)

"""PS3 / PKGi-inspired dark desktop theme for PySide6."""

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0e131d;
    color: #e6edf7;
    font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #e6edf7;
}

QTabWidget::pane {
    border: 1px solid #223047;
    background-color: #131a27;
    border-radius: 6px;
}

QTabBar::tab {
    background-color: #161f30;
    color: #9fb2cc;
    padding: 8px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    border: 1px solid #223047;
    border-bottom: none;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #1e2d47;
    color: #ffffff;
    border-color: #3b82f6;
}

QTabBar::tab:hover:!selected {
    background-color: #1a2538;
    color: #d8e4f5;
}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {
    background-color: #0c111a;
    color: #edf2fa;
    border: 1px solid #2a3a54;
    border-radius: 5px;
    padding: 5px 8px;
    selection-background-color: #2563eb;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border: 1px solid #3b82f6;
}

QPushButton {
    background-color: #1d2b44;
    color: #e6edf7;
    border: 1px solid #31476b;
    border-radius: 5px;
    padding: 6px 13px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #273b5e;
    border-color: #4f83d1;
}

QPushButton:pressed {
    background-color: #172338;
}

QPushButton:disabled {
    background-color: #151b26;
    color: #5b6b82;
    border-color: #202a3b;
}

QPushButton#primaryButton {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
}

QPushButton#primaryButton:hover {
    background-color: #3b82f6;
}

QPushButton#dangerButton {
    background-color: #7f1d1d;
    border: 1px solid #b91c1c;
    color: #fee2e2;
}

QPushButton#dangerButton:hover {
    background-color: #991b1b;
}

QTableView, QTableWidget {
    background-color: #0d121c;
    alternate-background-color: #121927;
    gridline-color: #1d293d;
    border: 1px solid #223047;
    border-radius: 5px;
    selection-background-color: #1e40af;
    selection-color: #ffffff;
}

QHeaderView::section {
    background-color: #172234;
    color: #b7c8e0;
    padding: 6px 8px;
    border: none;
    border-right: 1px solid #223047;
    border-bottom: 1px solid #2a3b57;
    font-weight: 700;
}

QProgressBar {
    background-color: #0b1018;
    border: 1px solid #25354f;
    border-radius: 4px;
    text-align: center;
    color: #e6edf7;
    min-height: 16px;
}

QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 3px;
}

QGroupBox {
    border: 1px solid #223047;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 12px;
    font-weight: 700;
    color: #93c5fd;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}

QCheckBox {
    spacing: 6px;
}

QStatusBar {
    background-color: #0b0f17;
    border-top: 1px solid #223047;
    color: #9fb2cc;
}

QScrollBar:vertical {
    background: #0d121c;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #2b3e5c;
    border-radius: 5px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #3d5882;
}
"""

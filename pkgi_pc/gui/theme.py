"""Curated color-palette themes for PKGi-PC (Rosé Pine, Catppuccin Mocha, Crimson Carbon, Emerald Dusk)."""

from __future__ import annotations

from pathlib import Path

_ASSETS = Path(__file__).resolve().parent / "assets"
_CHEVRON_DOWN = (_ASSETS / "chevron-down.svg").as_posix()
_CHEVRON_UP = (_ASSETS / "chevron-up.svg").as_posix()
_CHECK_ICON = (_ASSETS / "check.svg").as_posix()

DEFAULT_THEME = "rose_pine"

THEMES: dict[str, dict[str, str]] = {
    "rose_pine": {
        "label": "Rosé Pine (Plum & Iris)",
        "bg": "#191724",
        "sidebar": "#1f1d2e",
        "card": "#232136",
        "input": "#14121f",
        "input_focus": "#181626",
        "border": "#393552",
        "border_subtle": "#2a273f",
        "text": "#e0def4",
        "text_strong": "#faf8ff",
        "muted": "#908caa",
        "accent": "#c4a7e7",
        "accent_hover": "#d4bcf0",
        "accent_pressed": "#a887d4",
        "accent_text": "#191724",
        "accent_soft": "#2e2747",
        "accent_border": "#6e5a94",
        "secondary_accent": "#f6c177",
        "pill_remote_bg": "#2b2342",
        "pill_remote_border": "#c4a7e7",
        "pill_remote_text": "#e0def4",
        "table_bg": "#191724",
        "table_alt": "#1f1d2e",
        "table_hdr": "#26233a",
        "table_sel": "#3c325e",
        "progress_end": "#eb6f92",
        "danger_bg": "#471e2d",
        "danger_hover": "#63263c",
        "danger_border": "#eb6f92",
        "danger_text": "#ffd6e0",
        "btn_bg": "#2a273f",
        "btn_hover": "#34304f",
        "btn_border": "#44415a",
        "mono": "#9ccfd8",
    },
    "catppuccin_mocha": {
        "label": "Catppuccin Mocha (Mauve & Peach)",
        "bg": "#181825",
        "sidebar": "#1e1e2e",
        "card": "#242438",
        "input": "#11111b",
        "input_focus": "#151524",
        "border": "#3b3d57",
        "border_subtle": "#2a2b3d",
        "text": "#cdd6f4",
        "text_strong": "#f5f7ff",
        "muted": "#9399b2",
        "accent": "#cba6f7",
        "accent_hover": "#d9bafc",
        "accent_pressed": "#b48aea",
        "accent_text": "#11111b",
        "accent_soft": "#31284a",
        "accent_border": "#7b62a8",
        "secondary_accent": "#fab387",
        "pill_remote_bg": "#2c2445",
        "pill_remote_border": "#cba6f7",
        "pill_remote_text": "#e9d8ff",
        "table_bg": "#181825",
        "table_alt": "#1e1e2e",
        "table_hdr": "#26263a",
        "table_sel": "#3d335c",
        "progress_end": "#f5c2e7",
        "danger_bg": "#47202b",
        "danger_hover": "#662839",
        "danger_border": "#f38ba8",
        "danger_text": "#ffdbe5",
        "btn_bg": "#2a2b3d",
        "btn_hover": "#35374f",
        "btn_border": "#45475a",
        "mono": "#89dceb",
    },
    "crimson_carbon": {
        "label": "Crimson Carbon (Noir & Ruby)",
        "bg": "#101014",
        "sidebar": "#16161c",
        "card": "#1b1b23",
        "input": "#0b0b0e",
        "input_focus": "#121217",
        "border": "#30303d",
        "border_subtle": "#23232e",
        "text": "#ececf2",
        "text_strong": "#ffffff",
        "muted": "#9a9aa8",
        "accent": "#e11d48",
        "accent_hover": "#f43f5e",
        "accent_pressed": "#be123c",
        "accent_text": "#ffffff",
        "accent_soft": "#381420",
        "accent_border": "#881337",
        "secondary_accent": "#f59e0b",
        "pill_remote_bg": "#361320",
        "pill_remote_border": "#e11d48",
        "pill_remote_text": "#fda4af",
        "table_bg": "#111116",
        "table_alt": "#17171e",
        "table_hdr": "#1e1e28",
        "table_sel": "#4a1727",
        "progress_end": "#f59e0b",
        "danger_bg": "#47141d",
        "danger_hover": "#6b1928",
        "danger_border": "#be123c",
        "danger_text": "#fecdd3",
        "btn_bg": "#22222c",
        "btn_hover": "#2c2c38",
        "btn_border": "#3a3a4a",
        "mono": "#fbbf24",
    },
    "emerald_dusk": {
        "label": "Emerald Dusk (Forest & Jade)",
        "bg": "#0e1413",
        "sidebar": "#131c1a",
        "card": "#182421",
        "input": "#0a0f0e",
        "input_focus": "#0f1715",
        "border": "#2a3e39",
        "border_subtle": "#1f2e2a",
        "text": "#e2f0ec",
        "text_strong": "#f4fbf9",
        "muted": "#8da69f",
        "accent": "#10b981",
        "accent_hover": "#34d399",
        "accent_pressed": "#059669",
        "accent_text": "#062018",
        "accent_soft": "#12332a",
        "accent_border": "#0f766e",
        "secondary_accent": "#fbbf24",
        "pill_remote_bg": "#11332a",
        "pill_remote_border": "#10b981",
        "pill_remote_text": "#6ee7b7",
        "table_bg": "#0f1614",
        "table_alt": "#141e1c",
        "table_hdr": "#1a2824",
        "table_sel": "#174236",
        "progress_end": "#2dd4bf",
        "danger_bg": "#451920",
        "danger_hover": "#63202a",
        "danger_border": "#e11d48",
        "danger_text": "#fecdd3",
        "btn_bg": "#1e2e2a",
        "btn_hover": "#273b36",
        "btn_border": "#334d46",
        "mono": "#5eead4",
    },
}


def get_theme_palette(theme_key: str) -> dict[str, str]:
    return THEMES.get(theme_key, THEMES[DEFAULT_THEME])


def build_stylesheet(theme_key: str = DEFAULT_THEME) -> str:
    p = get_theme_palette(theme_key)
    return f"""
/* ==================== Base & Typography ==================== */
QMainWindow, QDialog {{
    background-color: {p['bg']};
    color: {p['text']};
    font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
}}

QWidget {{
    color: {p['text']};
}}

QLabel {{
    background: transparent;
}}

QLabel#pageTitle {{
    font-size: 20px;
    font-weight: 700;
    color: {p['text_strong']};
}}

QLabel#pageSubtitle {{
    font-size: 12px;
    color: {p['muted']};
}}

QLabel#sectionTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {p['text_strong']};
}}

QLabel#mutedLabel {{
    color: {p['muted']};
    font-size: 12px;
}}

QLabel#monoLabel {{
    font-family: "JetBrains Mono", "Cascadia Code", "Fira Code", monospace;
    font-size: 12px;
    color: {p['mono']};
}}

QLabel#countPill {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 2px 10px;
    color: {p['text']};
    font-size: 11px;
    font-weight: 600;
}}

QLabel#modePillRemote {{
    background-color: {p['pill_remote_bg']};
    border: 1px solid {p['pill_remote_border']};
    border-radius: 10px;
    padding: 3px 10px;
    color: {p['pill_remote_text']};
    font-size: 11px;
    font-weight: 600;
}}

QLabel#modePillLocal {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 3px 10px;
    color: {p['text']};
    font-size: 11px;
    font-weight: 600;
}}

QLabel#noticeBanner {{
    background-color: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
    border-radius: 8px;
    padding: 8px 12px;
    color: {p['text_strong']};
    font-size: 12px;
}}

/* ==================== Sidebar Rail ==================== */
QFrame#sidebar {{
    background-color: {p['sidebar']};
    border-right: 1px solid {p['border_subtle']};
}}

QLabel#brandTitle {{
    font-size: 15px;
    font-weight: 800;
    color: {p['text_strong']};
    letter-spacing: 0.3px;
}}

QLabel#brandVersion {{
    font-size: 11px;
    color: {p['muted']};
    font-weight: 600;
}}

QFrame#sidebarDivider {{
    background-color: {p['border_subtle']};
    max-height: 1px;
    min-height: 1px;
}}

QPushButton#navBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    color: {p['muted']};
    font-size: 13px;
    font-weight: 600;
    text-align: left;
    padding: 9px 12px;
}}

QPushButton#navBtn:hover {{
    background-color: {p['btn_bg']};
    color: {p['text_strong']};
}}

QPushButton#navBtn:checked {{
    background-color: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
    color: {p['text_strong']};
}}

QPushButton#navBtn:disabled {{
    background-color: transparent;
    border: 1px solid transparent;
    color: #555269;
}}

/* ==================== Cards & Containers ==================== */
QFrame#card {{
    background-color: {p['card']};
    border: 1px solid {p['border_subtle']};
    border-radius: 10px;
}}

QFrame#backendCard {{
    background-color: {p['card']};
    border: 1px solid {p['border']};
    border-radius: 10px;
}}

QFrame#footerBar {{
    background-color: {p['sidebar']};
    border-top: 1px solid {p['border_subtle']};
}}

QFrame#segmentedContainer {{
    background-color: {p['input']};
    border: 1px solid {p['border']};
    border-radius: 7px;
    padding: 2px;
}}

/* ==================== Segmented & Filter Pills ==================== */
QPushButton#segBtn {{
    background-color: transparent;
    border: none;
    border-radius: 5px;
    color: {p['muted']};
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#segBtn:hover {{
    color: {p['text_strong']};
}}

QPushButton#segBtn:checked {{
    background-color: {p['accent']};
    color: {p['accent_text']};
}}

QPushButton#filterPill {{
    background-color: {p['input']};
    border: 1px solid {p['border']};
    border-radius: 13px;
    color: {p['muted']};
    padding: 3px 11px;
    font-size: 11px;
    font-weight: 600;
    min-height: 20px;
}}

QPushButton#filterPill:hover {{
    border-color: {p['accent_border']};
    color: {p['text']};
}}

QPushButton#filterPill:checked {{
    background-color: {p['accent_soft']};
    border: 1px solid {p['accent']};
    color: {p['text_strong']};
}}

/* ==================== Inputs ==================== */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {{
    background-color: {p['input']};
    color: {p['text_strong']};
    border: 1px solid {p['border']};
    border-radius: 7px;
    padding: 6px 10px;
    selection-background-color: {p['accent']};
    selection-color: {p['accent_text']};
    min-height: 20px;
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {p['accent']};
    background-color: {p['input_focus']};
}}

QLineEdit:read-only {{
    background-color: {p['input']};
    color: {p['text']};
}}

QComboBox {{
    padding-right: 26px;
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
}}

QComboBox::down-arrow {{
    image: url({_CHEVRON_DOWN});
    width: 12px;
    height: 12px;
}}

QComboBox QAbstractItemView {{
    background-color: {p['card']};
    color: {p['text']};
    border: 1px solid {p['border']};
    border-radius: 6px;
    selection-background-color: {p['table_sel']};
    selection-color: {p['text_strong']};
    outline: 0;
    padding: 4px;
}}

QSpinBox {{
    padding-right: 20px;
}}

QSpinBox::up-button, QSpinBox::down-button {{
    background-color: {p['btn_bg']};
    border: none;
    border-left: 1px solid {p['border']};
    width: 18px;
}}

QSpinBox::up-button {{
    border-top-right-radius: 6px;
}}

QSpinBox::down-button {{
    border-bottom-right-radius: 6px;
}}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {p['btn_hover']};
}}

QSpinBox::up-arrow {{
    image: url({_CHEVRON_UP});
    width: 9px;
    height: 9px;
}}

QSpinBox::down-arrow {{
    image: url({_CHEVRON_DOWN});
    width: 9px;
    height: 9px;
}}

/* ==================== Buttons ==================== */
QPushButton {{
    background-color: {p['btn_bg']};
    color: {p['text']};
    border: 1px solid {p['btn_border']};
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
    min-height: 18px;
}}

QPushButton:hover {{
    background-color: {p['btn_hover']};
    border-color: {p['accent_border']};
    color: {p['text_strong']};
}}

QPushButton:pressed {{
    background-color: {p['input']};
}}

QPushButton:disabled {{
    background-color: {p['sidebar']};
    color: #5c5870;
    border-color: {p['border_subtle']};
}}

QPushButton#primaryButton {{
    background-color: {p['accent']};
    border: 1px solid {p['accent_hover']};
    color: {p['accent_text']};
}}

QPushButton#primaryButton:hover {{
    background-color: {p['accent_hover']};
}}

QPushButton#primaryButton:pressed {{
    background-color: {p['accent_pressed']};
}}

QPushButton#primaryButton:disabled {{
    background-color: {p['accent_soft']};
    border-color: {p['border_subtle']};
    color: {p['muted']};
}}

QPushButton#dangerButton {{
    background-color: {p['danger_bg']};
    border: 1px solid {p['danger_border']};
    color: {p['danger_text']};
}}

QPushButton#dangerButton:hover {{
    background-color: {p['danger_hover']};
    color: #ffffff;
}}

QPushButton#dangerButton:disabled {{
    background-color: {p['sidebar']};
    border-color: {p['border_subtle']};
    color: #6b535c;
}}

QPushButton#ghostButton {{
    background-color: transparent;
    border: 1px solid {p['border']};
    color: {p['text']};
    padding: 6px 12px;
}}

QPushButton#ghostButton:hover {{
    background-color: {p['btn_bg']};
    border-color: {p['accent_border']};
    color: {p['text_strong']};
}}

/* ==================== Tables (Zero Corner Bleed) ==================== */
QAbstractScrollArea {{
    background-color: {p['table_bg']};
}}

QTableView, QTableWidget {{
    background-color: {p['table_bg']};
    alternate-background-color: {p['table_alt']};
    gridline-color: transparent;
    border: 1px solid {p['border_subtle']};
    border-radius: 6px;
    selection-background-color: {p['table_sel']};
    selection-color: {p['text_strong']};
    outline: 0;
}}

QTableView::item, QTableWidget::item {{
    padding: 6px 10px;
    border-bottom: 1px solid {p['border_subtle']};
}}

QTableView::item:selected, QTableWidget::item:selected {{
    background-color: {p['table_sel']};
    color: {p['text_strong']};
}}

QHeaderView {{
    background-color: {p['table_hdr']};
    border: none;
}}

QHeaderView::section {{
    background-color: {p['table_hdr']};
    color: {p['muted']};
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid {p['border']};
    font-size: 12px;
    font-weight: 700;
}}

QTableCornerButton::section {{
    background-color: {p['table_hdr']};
    border: none;
}}

/* ==================== Progress Bars ==================== */
QProgressBar {{
    background-color: {p['input']};
    border: 1px solid {p['border']};
    border-radius: 5px;
    text-align: center;
    color: {p['text_strong']};
    font-size: 11px;
    font-weight: 600;
    min-height: 16px;
    max-height: 18px;
}}

QProgressBar::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p['accent']}, stop:1 {p['progress_end']});
    border-radius: 4px;
}}

/* ==================== Checkboxes, Menus, ScrollAreas ==================== */
QCheckBox {{
    spacing: 8px;
    color: {p['text']};
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {p['border']};
    background-color: {p['input']};
}}

QCheckBox::indicator:hover {{
    border-color: {p['accent']};
}}

QCheckBox::indicator:checked {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    image: url({_CHECK_ICON});
}}

QMenu {{
    background-color: {p['card']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 5px;
}}

QMenu::item {{
    padding: 7px 16px;
    border-radius: 5px;
    color: {p['text']};
}}

QMenu::item:selected {{
    background-color: {p['table_sel']};
    color: {p['text_strong']};
}}

QMenu::separator {{
    height: 1px;
    background: {p['border_subtle']};
    margin: 4px 8px;
}}

QScrollArea {{
    background: transparent;
    border: none;
}}

QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0;
}}

QScrollBar::handle:vertical {{
    background: {p['border']};
    border-radius: 4px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background: {p['accent_border']};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0 2px;
}}

QScrollBar::handle:horizontal {{
    background: {p['border']};
    border-radius: 4px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {p['accent_border']};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0;
}}

QToolTip {{
    background-color: {p['card']};
    color: {p['text_strong']};
    border: 1px solid {p['border']};
    border-radius: 6px;
    padding: 6px 9px;
}}
"""


DARK_STYLESHEET = build_stylesheet(DEFAULT_THEME)

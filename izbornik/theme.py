"""0ch00mexe Design System — strict matte monochrome QSS themes for PyQt6."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
MONO_FONT_STACK = '"JetBrainsMono Nerd Font", "JetBrains Mono", "IBM Plex Mono", monospace'
SANS_FONT_STACK = '"Inter", "Onest", -apple-system, sans-serif'


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg_canvas: str
    bg_surface: str
    bg_elevated: str
    bg_subtle: str
    border_subtle: str
    border_default: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent_bg: str
    accent_fg: str
    accent_hover: str
    dot_rgba: tuple[int, int, int, int]


DARK_PALETTE = ThemePalette(
    name="dark",
    bg_canvas="#131416",
    bg_surface="#181A1D",
    bg_elevated="#1E2024",
    bg_subtle="#15171A",
    border_subtle="#222428",
    border_default="#2B2E33",
    border_strong="#454952",
    text_primary="#F2F2F4",
    text_secondary="#A1A5AE",
    text_muted="#686C74",
    accent_bg="#F2F2F4",
    accent_fg="#131416",
    accent_hover="#D9DCE1",
    dot_rgba=(255, 255, 255, 14),
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    bg_canvas="#F7F7F8",
    bg_surface="#FFFFFF",
    bg_elevated="#EFEFF1",
    bg_subtle="#F2F3F5",
    border_subtle="#E4E6EA",
    border_default="#D5D8DE",
    border_strong="#131416",
    text_primary="#131416",
    text_secondary="#4E525A",
    text_muted="#767A82",
    accent_bg="#131416",
    accent_fg="#F7F7F8",
    accent_hover="#2A2D32",
    dot_rgba=(19, 20, 22, 18),
)


def get_palette(theme: str) -> ThemePalette:
    return LIGHT_PALETTE if theme == "light" else DARK_PALETTE


def build_stylesheet(theme: str = "dark") -> str:
    p = get_palette(theme)
    chevron_file = (ASSETS_DIR / f"chevron-{p.name}.svg").as_posix()
    return f"""
/* === 0ch00mexe Strict Matte Monochrome ({p.name.upper()}) === */
QMainWindow, QDialog {{
    background-color: {p.bg_canvas};
    color: {p.text_primary};
    font-family: {SANS_FONT_STACK};
    font-size: 13px;
}}

QWidget {{
    color: {p.text_primary};
    font-family: {SANS_FONT_STACK};
    selection-background-color: {p.accent_bg};
    selection-color: {p.accent_fg};
}}

/* Terminal top bar */
QFrame#TopBar {{
    background-color: {p.bg_subtle};
    border: none;
    border-bottom: 1px solid {p.border_subtle};
}}

QLabel#TerminalPath {{
    font-family: {MONO_FONT_STACK};
    font-size: 13px;
    font-weight: 600;
    color: {p.text_primary};
    letter-spacing: -0.2px;
}}

QLabel#TerminalStatus {{
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    color: {p.text_muted};
    letter-spacing: 1.4px;
}}

QLabel#DotActive {{
    background-color: {p.text_primary};
    border-radius: 4px;
    min-width: 8px;
    max-width: 8px;
    min-height: 8px;
    max-height: 8px;
}}

QLabel#DotMuted {{
    background-color: {p.border_strong};
    border-radius: 4px;
    min-width: 8px;
    max-width: 8px;
    min-height: 8px;
    max-height: 8px;
}}

/* Panels & Cards */
QFrame#Panel {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_default};
    border-radius: 6px;
}}

QFrame#SubtlePanel {{
    background-color: {p.bg_subtle};
    border: 1px solid {p.border_subtle};
    border-radius: 4px;
}}

QFrame#Divider {{
    background-color: {p.border_subtle};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}

/* Section headers: // 01 · SECTION */
QLabel#SectionHeader {{
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    font-weight: 600;
    color: {p.text_muted};
    letter-spacing: 1.5px;
}}

QLabel#MonoMeta {{
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    color: {p.text_muted};
}}

QLabel#MonoValue {{
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
    color: {p.text_primary};
}}

QLabel#SecondaryText {{
    font-size: 12px;
    color: {p.text_secondary};
}}

QLabel#Badge {{
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    color: {p.text_secondary};
    background-color: {p.bg_elevated};
    border: 1px solid {p.border_default};
    border-radius: 4px;
    padding: 2px 8px;
    max-height: 22px;
}}

/* Buttons */
QPushButton {{
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
    font-weight: 500;
    color: {p.text_primary};
    background-color: {p.bg_surface};
    border: 1px solid {p.border_default};
    border-radius: 4px;
    padding: 7px 14px;
}}

QPushButton:hover {{
    background-color: {p.bg_elevated};
    border-color: {p.border_strong};
}}

QPushButton:pressed {{
    background-color: {p.bg_subtle};
}}

QPushButton:disabled {{
    color: {p.text_muted};
    border-color: {p.border_subtle};
    background-color: {p.bg_subtle};
}}

QPushButton#PrimaryButton {{
    background-color: {p.accent_bg};
    color: {p.accent_fg};
    border: 1px solid {p.accent_bg};
    font-weight: 700;
    padding: 8px 18px;
}}

QPushButton#PrimaryButton:hover {{
    background-color: {p.accent_hover};
    border-color: {p.accent_hover};
}}

QPushButton#PrimaryButton:disabled {{
    background-color: {p.border_subtle};
    color: {p.text_muted};
    border-color: {p.border_subtle};
}}

QPushButton#GhostButton {{
    background-color: transparent;
    border: 1px solid {p.border_subtle};
    color: {p.text_secondary};
    padding: 4px 10px;
    font-size: 11px;
}}

QPushButton#GhostButton:hover {{
    border-color: {p.border_strong};
    color: {p.text_primary};
    background-color: {p.bg_elevated};
}}

QPushButton#FilterTab {{
    background-color: transparent;
    border: 1px solid {p.border_subtle};
    color: {p.text_muted};
    padding: 3px 9px;
    font-size: 11px;
    border-radius: 3px;
}}

QPushButton#FilterTab:hover {{
    border-color: {p.border_strong};
    color: {p.text_primary};
}}

QPushButton#FilterTab:checked {{
    background-color: {p.bg_elevated};
    border-color: {p.border_strong};
    color: {p.text_primary};
    font-weight: 600;
}}

QPushButton#TinyButton {{
    background-color: transparent;
    border: 1px solid {p.border_default};
    color: {p.text_secondary};
    border-radius: 3px;
    padding: 2px 7px;
    font-size: 11px;
}}

QPushButton#TinyButton:hover {{
    border-color: {p.border_strong};
    color: {p.text_primary};
    background-color: {p.bg_elevated};
}}

/* Inputs */
QLineEdit, QPlainTextEdit, QTextEdit, QDoubleSpinBox {{
    background-color: {p.bg_canvas};
    color: {p.text_primary};
    border: 1px solid {p.border_default};
    border-radius: 4px;
    padding: 6px 10px;
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
}}

QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QDoubleSpinBox:focus {{
    border-color: {p.border_strong};
}}

QPlainTextEdit#LogOutput {{
    background-color: {p.bg_canvas};
    color: {p.text_secondary};
    border: 1px solid {p.border_subtle};
    border-radius: 4px;
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    padding: 6px 8px;
}}

/* ComboBoxes (edition & format dropdowns) */
QComboBox {{
    background-color: {p.bg_canvas};
    color: {p.text_primary};
    border: 1px solid {p.border_default};
    border-radius: 4px;
    padding: 4px 22px 4px 8px;
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
    min-height: 22px;
}}

QComboBox:hover {{
    border-color: {p.border_strong};
    background-color: {p.bg_elevated};
}}

QComboBox:focus {{
    border-color: {p.border_strong};
}}

QComboBox:disabled {{
    color: {p.text_muted};
    border-color: {p.border_subtle};
    background-color: {p.bg_subtle};
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid {p.border_subtle};
}}

QComboBox::down-arrow {{
    image: url({chevron_file});
    width: 11px;
    height: 11px;
}}

QComboBox QAbstractItemView {{
    background-color: {p.bg_surface};
    color: {p.text_primary};
    border: 1px solid {p.border_strong};
    outline: 0px;
    padding: 4px;
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
    selection-background-color: {p.bg_elevated};
    selection-color: {p.text_primary};
}}

QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    border-radius: 3px;
    min-height: 24px;
}}

QComboBox QAbstractItemView::item:hover {{
    background-color: {p.bg_elevated};
}}

/* CheckBoxes */
QCheckBox {{
    spacing: 8px;
    color: {p.text_secondary};
    font-size: 12px;
}}

QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {p.border_default};
    border-radius: 3px;
    background-color: {p.bg_canvas};
}}

QCheckBox::indicator:hover {{
    border-color: {p.border_strong};
}}

QCheckBox::indicator:checked {{
    background-color: {p.accent_bg};
    border-color: {p.accent_bg};
}}

/* Tables */
QTableWidget {{
    background-color: {p.bg_surface};
    alternate-background-color: {p.bg_subtle};
    color: {p.text_primary};
    gridline-color: {p.border_subtle};
    border: 1px solid {p.border_default};
    border-radius: 6px;
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
    outline: 0;
}}

QTableWidget::item {{
    padding: 6px 8px;
    border-bottom: 1px solid {p.border_subtle};
}}

QTableWidget::item:selected {{
    background-color: {p.bg_elevated};
    color: {p.text_primary};
}}

QHeaderView::section {{
    background-color: {p.bg_subtle};
    color: {p.text_muted};
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
    border: none;
    border-bottom: 1px solid {p.border_default};
    border-right: 1px solid {p.border_subtle};
    padding: 8px 8px;
    text-align: left;
}}

/* Flat 3px progress bar */
QProgressBar {{
    background-color: {p.border_subtle};
    border: none;
    border-radius: 1px;
    min-height: 3px;
    max-height: 3px;
    text-align: center;
}}

QProgressBar::chunk {{
    background-color: {p.text_primary};
    border-radius: 1px;
}}

/* Splitter */
QSplitter::handle {{
    background-color: transparent;
}}

QSplitter::handle:horizontal {{
    width: 10px;
}}

QSplitter::handle:vertical {{
    height: 10px;
}}

/* Scrollbars */
QScrollBar:vertical {{
    background: {p.bg_canvas};
    width: 8px;
    margin: 0px;
}}

QScrollBar::handle:vertical {{
    background: {p.border_default};
    border-radius: 4px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background: {p.border_strong};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    height: 0px;
    background: none;
}}

QScrollBar:horizontal {{
    background: {p.bg_canvas};
    height: 8px;
    margin: 0px;
}}

QScrollBar::handle:horizontal {{
    background: {p.border_default};
    border-radius: 4px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {p.border_strong};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    width: 0px;
    background: none;
}}

QToolTip {{
    background-color: {p.bg_elevated};
    color: {p.text_primary};
    border: 1px solid {p.border_strong};
    padding: 5px 8px;
    font-family: {MONO_FONT_STACK};
    font-size: 11px;
}}
"""

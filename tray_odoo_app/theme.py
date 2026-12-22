"""Aktiv design system for the Inventor -> Odoo connector.

Single source of truth for colours, the application-wide Qt Style Sheet
and the small indicator images Qt Style Sheets need (checkbox ticks,
combo-box chevrons).

The indicator images are drawn with QPainter at runtime and cached in the
temp folder instead of being shipped as data files, so they always exist
- from source and from the frozen PyInstaller exe alike - without any
extra ``--add-data`` entries in the build script.

Brand colour comes from the official aktiv logo (white on #22317D).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QPixmap


# ── Design tokens ───────────────────────────────────────────────────────
class C:
    BRAND = "#22317D"        # official logo background (Aktiv-Logo.svg)
    BRAND_HOVER = "#1B2868"
    BRAND_PRESSED = "#151F54"
    BRAND_SOFT = "#EAEDF8"   # selected rows, active step
    BRAND_SOFT_2 = "#D3D9EF"
    BRAND_ACCENT = "#8E9AD6"

    INK = "#1D2030"
    INK_2 = "#474C61"
    MUTED = "#7A7F94"
    LINE = "#E3E5EC"
    LINE_SOFT = "#EEF0F4"
    BG = "#F5F6FA"
    CARD = "#FFFFFF"
    HEADER_BG = "#FAFAFC"

    GREEN = "#1E8A4C"
    GREEN_SOFT = "#E5F4EC"
    BLUE = "#2459C4"
    BLUE_SOFT = "#E8EFFC"
    AMBER = "#A96400"
    AMBER_SOFT = "#FFF3DE"
    RED = "#C0392B"
    RED_SOFT = "#FCEBE9"
    SLATE = "#4F5A72"
    SLATE_SOFT = "#EDF0F5"


# Chip styles: key -> (text colour, background colour)
CHIP_STYLES = {
    "new": (C.GREEN, C.GREEN_SOFT),
    "update": (C.BLUE, C.BLUE_SOFT),
    "unknown": (C.MUTED, C.SLATE_SOFT),
    "part": (C.SLATE, C.SLATE_SOFT),
    "assembly": (C.BRAND, C.BRAND_SOFT),
    "warn": (C.AMBER, C.AMBER_SOFT),
    "error": (C.RED, C.RED_SOFT),
    "ok": (C.GREEN, C.GREEN_SOFT),
    "brand": (C.BRAND, C.BRAND_SOFT),
    "muted": (C.MUTED, C.SLATE_SOFT),
}


# ── Runtime-drawn indicator images ──────────────────────────────────────
_ASSET_DIR = Path(tempfile.gettempdir()) / "aktiv_sw_connector_ui"


def _save(pixmap: QPixmap, name: str) -> str:
    _ASSET_DIR.mkdir(parents=True, exist_ok=True)
    path = _ASSET_DIR / name
    pixmap.save(str(path), "PNG")
    # Qt Style Sheets want forward slashes, even on Windows.
    return path.resolve().as_posix()


def _checkbox_pixmap(state: str, scale: int = 3) -> QPixmap:
    size = 18 * scale
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    rect = QRectF(1 * scale, 1 * scale, 16 * scale, 16 * scale)
    radius = 4 * scale
    if state == "off":
        p.setPen(QPen(QColor("#B4B8C6"), 1.5 * scale))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    else:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(C.BRAND))
        p.drawRoundedRect(rect, radius, radius)
        pen = QPen(QColor("#FFFFFF"), 2.2 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        if state == "on":
            path = QPainterPath(QPointF(5 * scale, 9.3 * scale))
            path.lineTo(QPointF(7.8 * scale, 12 * scale))
            path.lineTo(QPointF(13 * scale, 6.2 * scale))
            p.drawPath(path)
        else:  # partial
            p.drawLine(QPointF(5.5 * scale, 9 * scale), QPointF(12.5 * scale, 9 * scale))
    p.end()
    return pm


def _chevron_pixmap(color: str, scale: int = 3) -> QPixmap:
    pm = QPixmap(12 * scale, 12 * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(color), 1.6 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    path = QPainterPath(QPointF(3 * scale, 4.5 * scale))
    path.lineTo(QPointF(6 * scale, 7.5 * scale))
    path.lineTo(QPointF(9 * scale, 4.5 * scale))
    p.drawPath(path)
    p.end()
    return pm


def _branch_pixmap(open_: bool, scale: int = 3) -> QPixmap:
    pm = QPixmap(12 * scale, 12 * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(C.MUTED), 1.6 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if open_:
        path = QPainterPath(QPointF(3 * scale, 4.5 * scale))
        path.lineTo(QPointF(6 * scale, 7.5 * scale))
        path.lineTo(QPointF(9 * scale, 4.5 * scale))
    else:
        path = QPainterPath(QPointF(4.5 * scale, 3 * scale))
        path.lineTo(QPointF(7.5 * scale, 6 * scale))
        path.lineTo(QPointF(4.5 * scale, 9 * scale))
    p.drawPath(path)
    p.end()
    return pm


def _build_assets() -> dict:
    return {
        "check_on": _save(_checkbox_pixmap("on"), "check_on.png"),
        "check_off": _save(_checkbox_pixmap("off"), "check_off.png"),
        "check_partial": _save(_checkbox_pixmap("partial"), "check_partial.png"),
        "chevron": _save(_chevron_pixmap(C.MUTED), "chevron.png"),
        "branch_open": _save(_branch_pixmap(True), "branch_open.png"),
        "branch_closed": _save(_branch_pixmap(False), "branch_closed.png"),
    }


# ── Palette + stylesheet ────────────────────────────────────────────────
def apply_palette(app) -> None:
    """Fixed light palette (Fusion) so Windows dark mode never leaks
    light-on-light text into controls the stylesheet doesn't recolour."""
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(C.BG))
    pal.setColor(QPalette.WindowText, QColor(C.INK))
    pal.setColor(QPalette.Base, QColor(C.CARD))
    pal.setColor(QPalette.AlternateBase, QColor("#FAFAFD"))
    pal.setColor(QPalette.Text, QColor(C.INK))
    pal.setColor(QPalette.PlaceholderText, QColor(C.MUTED))
    pal.setColor(QPalette.Button, QColor(C.CARD))
    pal.setColor(QPalette.ButtonText, QColor(C.INK))
    pal.setColor(QPalette.ToolTipBase, QColor(C.INK))
    pal.setColor(QPalette.ToolTipText, QColor("#FFFFFF"))
    pal.setColor(QPalette.Highlight, QColor(C.BRAND))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.Link, QColor(C.BRAND))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(C.MUTED))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(C.MUTED))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#A7ABBA"))
    app.setPalette(pal)


def build_stylesheet() -> str:
    a = _build_assets()
    return f"""
* {{ font-family: "Segoe UI", "Inter", sans-serif; font-size: 10pt; color: {C.INK}; }}
QDialog, QMainWindow {{ background: {C.BG}; }}
QWidget#Page, QWidget#Canvas {{ background: {C.BG}; }}
QToolTip {{ background: {C.INK}; color: #FFFFFF; border: none; padding: 6px 8px; border-radius: 6px; }}

/* Text roles */
QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-size: 17pt; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 13pt; font-weight: 700; }}
QLabel[role="h3"] {{ font-size: 11pt; font-weight: 600; }}
QLabel[role="muted"] {{ color: {C.MUTED}; }}
QLabel[role="small"] {{ color: {C.MUTED}; font-size: 9pt; }}
QLabel[role="section"] {{ color: {C.MUTED}; font-size: 8pt; font-weight: 700; letter-spacing: 1px; }}
QLabel[role="kpi"] {{ font-size: 22pt; font-weight: 700; }}
QLabel[role="link"] {{ color: {C.BRAND}; }}

/* Surfaces */
QFrame[card="true"] {{ background: {C.CARD}; border: 1px solid {C.LINE}; border-radius: 10px; }}
QFrame[bar="top"] {{ background: {C.CARD}; border: none; border-bottom: 1px solid {C.LINE}; }}
QFrame[bar="bottom"] {{ background: {C.CARD}; border: none; border-top: 1px solid {C.LINE}; }}
QFrame[bar="status"] {{ background: {C.CARD}; border: none; border-top: 1px solid {C.LINE}; }}
QFrame[bar="status"] QLabel {{ color: {C.MUTED}; font-size: 9pt; }}
QFrame#Sidebar {{ background: {C.BRAND}; border: none; }}
QFrame#Sidebar QLabel {{ color: #FFFFFF; }}
QFrame[banner="info"] {{ background: {C.BLUE_SOFT}; border: 1px solid #CFDDF7; border-radius: 8px; }}
QFrame[banner="error"] {{ background: {C.RED_SOFT}; border: 1px solid #F3CBC6; border-radius: 8px; }}
QFrame[banner="warn"] {{ background: {C.AMBER_SOFT}; border: 1px solid #F4DDB3; border-radius: 8px; }}
QFrame[banner="ok"] {{ background: {C.GREEN_SOFT}; border: 1px solid #C4E6D2; border-radius: 8px; }}
QFrame[banner] QLabel {{ background: transparent; }}

/* Buttons */
QPushButton {{
    background: {C.CARD}; color: {C.INK}; border: 1px solid #D5D8E2; border-radius: 7px;
    padding: 7px 14px; font-weight: 600; min-height: 20px;
}}
QPushButton:hover {{ background: #F4F4F9; border-color: #C5C9D6; }}
QPushButton:pressed {{ background: #ECECF4; }}
QPushButton:disabled {{ color: #A7ABBA; background: #F6F7FA; border-color: {C.LINE}; }}
QPushButton:focus {{ outline: none; border-color: {C.BRAND_ACCENT}; }}
QPushButton[variant="primary"] {{ background: {C.BRAND}; color: #FFFFFF; border: 1px solid {C.BRAND}; }}
QPushButton[variant="primary"]:hover {{ background: {C.BRAND_HOVER}; border-color: {C.BRAND_HOVER}; }}
QPushButton[variant="primary"]:pressed {{ background: {C.BRAND_PRESSED}; }}
QPushButton[variant="primary"]:disabled {{ background: #A3AAD0; border-color: #A3AAD0; color: #F2F3FA; }}
QPushButton[variant="ghost"] {{ background: transparent; border: 1px solid transparent; color: {C.INK_2}; }}
QPushButton[variant="ghost"]:hover {{ background: #ECEDF3; }}
QPushButton[variant="link"] {{ background: transparent; border: none; color: {C.BRAND}; padding: 0; font-weight: 600; text-decoration: underline; }}
QPushButton[size="lg"] {{ padding: 9px 20px; font-size: 10.5pt; }}
QPushButton[size="sm"] {{ padding: 4px 10px; font-size: 9pt; min-height: 16px; }}
QPushButton[chip="true"] {{ border-radius: 14px; padding: 4px 12px; font-size: 9pt; }}
QPushButton[chip="true"]:checked {{ background: {C.INK}; color: #FFFFFF; border-color: {C.INK}; }}

/* Inputs */
QLineEdit, QComboBox, QSpinBox {{
    background: {C.CARD}; border: 1px solid #D5D8E2; border-radius: 7px; padding: 6px 10px;
    selection-background-color: {C.BRAND}; selection-color: #FFFFFF; min-height: 20px;
}}
QLineEdit:hover, QComboBox:hover {{ border-color: #BFC3D1; }}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {C.BRAND}; }}
QLineEdit[state="error"] {{ border: 1px solid {C.RED}; }}
QLineEdit:disabled, QComboBox:disabled {{ background: #F6F7FA; color: {C.MUTED}; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 26px; border: none; }}
QComboBox::down-arrow {{ image: url({a["chevron"]}); width: 12px; height: 12px; }}
QComboBox QLineEdit {{ border: none; padding: 0; background: transparent; }}
QComboBox QAbstractItemView {{
    background: {C.CARD}; border: 1px solid {C.LINE}; border-radius: 6px; padding: 4px; outline: none;
    selection-background-color: {C.BRAND_SOFT}; selection-color: {C.INK};
}}
QComboBox[mapped="true"] {{ border-color: #9FD2B5; background: #F7FCF9; }}
QComboBox[suggested="true"] {{ border: 1px dashed {C.GREEN}; }}

/* Check boxes (also item-view check indicators) */
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QAbstractItemView::indicator {{ width: 18px; height: 18px; }}
QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {{ image: url({a["check_off"]}); }}
QCheckBox::indicator:checked, QAbstractItemView::indicator:checked {{ image: url({a["check_on"]}); }}
QCheckBox::indicator:indeterminate, QAbstractItemView::indicator:indeterminate {{ image: url({a["check_partial"]}); }}

/* Trees / tables */
QTreeView, QTableView, QTableWidget, QTreeWidget, QListWidget {{
    background: {C.CARD}; border: 1px solid {C.LINE}; border-radius: 10px;
    alternate-background-color: #FAFAFD; gridline-color: {C.LINE_SOFT}; outline: none;
    selection-background-color: {C.BRAND_SOFT}; selection-color: {C.INK};
}}
QTreeView::item, QTableView::item {{ padding: 0 6px; border-bottom: 1px solid {C.LINE_SOFT}; }}
QTreeView::item:hover, QTableView::item:hover {{ background: #F5F6FC; }}
QTreeView::item:selected, QTableView::item:selected {{ background: {C.BRAND_SOFT}; color: {C.INK}; }}
QTreeView::branch {{ background: transparent; border-bottom: 1px solid {C.LINE_SOFT}; }}
QTreeView::branch:selected {{ background: {C.BRAND_SOFT}; }}
QTreeView::branch:has-children:!has-siblings:closed, QTreeView::branch:closed:has-children:has-siblings {{ image: url({a["branch_closed"]}); }}
QTreeView::branch:open:has-children:!has-siblings, QTreeView::branch:open:has-children:has-siblings {{ image: url({a["branch_open"]}); }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{
    background: {C.HEADER_BG}; color: {C.MUTED}; font-size: 8pt; font-weight: 700;
    padding: 9px 8px; border: none; border-bottom: 1px solid {C.LINE};
}}
QHeaderView::section:first {{ border-top-left-radius: 10px; }}
QListWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {C.LINE_SOFT}; }}

/* Tabs (used sparingly) */
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {C.MUTED}; padding: 10px 4px; margin-right: 18px; border: none; border-bottom: 2px solid transparent; font-weight: 600; }}
QTabBar::tab:selected {{ color: {C.BRAND}; border-bottom: 2px solid {C.BRAND}; }}
QTabBar::tab:hover {{ color: {C.INK}; }}

/* Progress */
QProgressBar {{ background: {C.LINE_SOFT}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {C.BRAND}; border-radius: 4px; }}

/* Scrollbars */
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #CFD2DC; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #B5B9C6; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #CFD2DC; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* Splitter */
QSplitter::handle {{ background: transparent; }}

/* Menus (tray + context menus) */
QMenu {{ background: {C.CARD}; border: 1px solid {C.LINE}; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 8px 26px 8px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {C.BRAND_SOFT}; color: {C.INK}; }}
QMenu::item:disabled {{ color: {C.MUTED}; }}
QMenu::separator {{ height: 1px; background: {C.LINE}; margin: 5px 8px; }}
QMenu::indicator {{ width: 16px; height: 16px; }}

QMessageBox {{ background: {C.CARD}; }}
QMessageBox QLabel {{ min-width: 280px; }}
"""

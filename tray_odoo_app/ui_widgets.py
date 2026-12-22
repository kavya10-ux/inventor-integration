"""Reusable, theme-aware widgets for the connector UI.

Everything here is drawn with QPainter or styled through ``theme.py`` -
no image files are required, so nothing new has to be bundled by the
PyInstaller build.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from .theme import C, CHIP_STYLES

CHIP_ROLE = Qt.UserRole + 20      # (text, kind) tuple -> painted as a pill
ISSUE_ROLE = Qt.UserRole + 21     # list[str] of warnings -> painted as an icon


# ── Small factories ─────────────────────────────────────────────────────
def label(text: str = "", role: Optional[str] = None, wrap: bool = False,
          selectable: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.PlainText)
    if role:
        lbl.setProperty("role", role)
    if wrap:
        lbl.setWordWrap(True)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lbl


def button(text: str, variant: Optional[str] = None, size: Optional[str] = None,
           icon: Optional[QIcon] = None, on_click: Optional[Callable] = None) -> QPushButton:
    btn = QPushButton(text)
    if variant:
        btn.setProperty("variant", variant)
    if size:
        btn.setProperty("size", size)
    if icon is not None:
        btn.setIcon(icon)
        btn.setIconSize(QSize(16, 16))
    btn.setCursor(Qt.PointingHandCursor)
    if on_click is not None:
        btn.clicked.connect(on_click)
    return btn


def card(parent: Optional[QWidget] = None) -> QFrame:
    frame = QFrame(parent)
    frame.setProperty("card", True)
    return frame


def repolish(widget: QWidget) -> None:
    """Re-apply the stylesheet after changing a dynamic property."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def hline() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {C.LINE}; border: none;")
    return line


# ── Painted icons ───────────────────────────────────────────────────────
def make_icon(kind: str, color: str = C.INK_2, size: int = 16) -> QIcon:
    scale = 3
    s = size * scale
    pm = QPixmap(s, s)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.6 * scale * size / 16, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    u = s / 16.0  # 16-unit grid

    def pt(x, y):
        return QPointF(x * u, y * u)

    if kind == "search":
        p.drawEllipse(QRectF(2.5 * u, 2.5 * u, 8.5 * u, 8.5 * u))
        p.drawLine(pt(9.8, 9.8), pt(13.5, 13.5))
    elif kind == "check":
        path = QPainterPath(pt(3, 8.5)); path.lineTo(pt(6.5, 12)); path.lineTo(pt(13, 4.5))
        p.drawPath(path)
    elif kind == "warning":
        path = QPainterPath(pt(8, 2)); path.lineTo(pt(14.5, 13.5)); path.lineTo(pt(1.5, 13.5)); path.closeSubpath()
        p.drawPath(path)
        p.drawLine(pt(8, 6.5), pt(8, 9.5))
        p.drawPoint(pt(8, 11.7))
    elif kind == "arrow-right":
        p.drawLine(pt(3, 8), pt(13, 8))
        path = QPainterPath(pt(9, 4)); path.lineTo(pt(13, 8)); path.lineTo(pt(9, 12))
        p.drawPath(path)
    elif kind == "arrow-left":
        p.drawLine(pt(3, 8), pt(13, 8))
        path = QPainterPath(pt(7, 4)); path.lineTo(pt(3, 8)); path.lineTo(pt(7, 12))
        p.drawPath(path)
    elif kind == "external":
        path = QPainterPath(pt(7, 3.5)); path.lineTo(pt(3.5, 3.5)); path.lineTo(pt(3.5, 12.5))
        path.lineTo(pt(12.5, 12.5)); path.lineTo(pt(12.5, 9))
        p.drawPath(path)
        p.drawLine(pt(8, 8), pt(13, 3))
        path = QPainterPath(pt(9.5, 3)); path.lineTo(pt(13, 3)); path.lineTo(pt(13, 6.5))
        p.drawPath(path)
    elif kind == "refresh":
        p.drawArc(QRectF(3 * u, 3 * u, 10 * u, 10 * u), 30 * 16, 280 * 16)
        path = QPainterPath(pt(13.2, 2.8)); path.lineTo(pt(13, 6.2)); path.lineTo(pt(9.7, 5.6))
        p.drawPath(path)
    elif kind == "eye":
        path = QPainterPath(pt(1.5, 8)); path.quadTo(pt(8, 1), pt(14.5, 8)); path.quadTo(pt(8, 15), pt(1.5, 8))
        p.drawPath(path)
        p.drawEllipse(QRectF(6 * u, 6 * u, 4 * u, 4 * u))
    elif kind == "upload":
        path = QPainterPath(pt(4.5, 12.5)); path.cubicTo(pt(0.5, 12.5), pt(1, 6.5), pt(5, 7))
        path.cubicTo(pt(5.5, 2.5), pt(11.5, 2.5), pt(12, 6.5)); path.cubicTo(pt(15.5, 7), pt(15.5, 12.5), pt(11.5, 12.5))
        p.drawPath(path)
        p.drawLine(pt(8, 7.5), pt(8, 14))
        path = QPainterPath(pt(5.8, 9.5)); path.lineTo(pt(8, 7.3)); path.lineTo(pt(10.2, 9.5))
        p.drawPath(path)
    elif kind == "folder":
        path = QPainterPath(pt(2, 4)); path.lineTo(pt(6.5, 4)); path.lineTo(pt(8, 5.5)); path.lineTo(pt(14, 5.5))
        path.lineTo(pt(14, 12.5)); path.lineTo(pt(2, 12.5)); path.closeSubpath()
        p.drawPath(path)
    elif kind == "expand":
        for y in (4.5, 8, 11.5):
            p.drawLine(pt(3, y), pt(13, y))
    elif kind == "close":
        p.drawLine(pt(4, 4), pt(12, 12)); p.drawLine(pt(12, 4), pt(4, 12))
    elif kind == "sparkle":
        path = QPainterPath(pt(8, 2)); path.quadTo(pt(8.6, 7.4), pt(14, 8)); path.quadTo(pt(8.6, 8.6), pt(8, 14))
        path.quadTo(pt(7.4, 8.6), pt(2, 8)); path.quadTo(pt(7.4, 7.4), pt(8, 2))
        p.setBrush(QColor(color)); p.drawPath(path)
    elif kind == "save":
        path = QPainterPath(pt(3, 2.5)); path.lineTo(pt(11, 2.5)); path.lineTo(pt(13.5, 5)); path.lineTo(pt(13.5, 13.5))
        path.lineTo(pt(3, 13.5)); path.closeSubpath()
        p.drawPath(path)
        p.drawRect(QRectF(5.5 * u, 9 * u, 5.5 * u, 4.5 * u))
    elif kind == "minimize":
        p.drawLine(pt(3.5, 12), pt(12.5, 12))
        path = QPainterPath(pt(5.5, 5)); path.lineTo(pt(8, 7.5)); path.lineTo(pt(10.5, 5))
        p.drawPath(path)
        p.drawLine(pt(8, 2.5), pt(8, 7.5))
    elif kind == "play":
        path = QPainterPath(pt(5, 3)); path.lineTo(pt(13, 8)); path.lineTo(pt(5, 13)); path.closeSubpath()
        p.setBrush(QColor(color)); p.drawPath(path)
    elif kind == "plug":
        p.drawLine(pt(6, 2.5), pt(6, 5.5)); p.drawLine(pt(10, 2.5), pt(10, 5.5))
        path = QPainterPath(pt(4, 5.5)); path.lineTo(pt(12, 5.5)); path.lineTo(pt(12, 8))
        path.quadTo(pt(12, 11.5), pt(8, 11.5)); path.quadTo(pt(4, 11.5), pt(4, 8)); path.closeSubpath()
        p.drawPath(path)
        p.drawLine(pt(8, 11.5), pt(8, 14))
    elif kind == "info":
        p.drawEllipse(QRectF(2 * u, 2 * u, 12 * u, 12 * u))
        p.drawLine(pt(8, 7.2), pt(8, 11)); p.drawPoint(pt(8, 5))
    elif kind == "power":
        p.drawArc(QRectF(3 * u, 3.5 * u, 10 * u, 10 * u), 120 * 16, 300 * 16)
        p.drawLine(pt(8, 2), pt(8, 8))
    elif kind == "clock":
        p.drawEllipse(QRectF(2 * u, 2 * u, 12 * u, 12 * u))
        p.drawLine(pt(8, 8), pt(8, 4.8)); p.drawLine(pt(8, 8), pt(10.5, 9.5))
    elif kind == "file":
        path = QPainterPath(pt(4, 2)); path.lineTo(pt(9.5, 2)); path.lineTo(pt(12.5, 5)); path.lineTo(pt(12.5, 14))
        path.lineTo(pt(4, 14)); path.closeSubpath()
        p.drawPath(path)
        p.drawLine(pt(6, 8), pt(10.5, 8)); p.drawLine(pt(6, 10.5), pt(10.5, 10.5))
    elif kind == "list":
        for y in (4, 8, 12):
            p.drawPoint(pt(3, y)); p.drawLine(pt(6, y), pt(13.5, y))
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)


# ── Brand logo ──────────────────────────────────────────────────────────
_MODULE_DIR = Path(__file__).resolve().parent
_LOGO_CANDIDATES = [
    _MODULE_DIR / "aktiv_logo.svg",
    _MODULE_DIR.parent / "assets" / "aktiv_logo.svg",
]


def _find_logo_svg() -> Optional[Path]:
    for candidate in _LOGO_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def paint_logo(p: QPainter, rect: QRectF, fg: QColor, accent: QColor) -> None:
    """Paint the aktiv mark (dotted arrow) + wordmark into ``rect``.

    Placeholder drawing that mirrors the supplied logo. As soon as an
    ``aktiv_logo.svg`` is dropped next to this module (or into
    ``assets/``) :class:`LogoWidget` renders that file instead.
    """
    # Logical canvas: 132 x 36 units.
    sx = rect.width() / 132.0
    sy = rect.height() / 36.0
    s = min(sx, sy)
    ox = rect.left() + (rect.width() - 132 * s) / 2
    oy = rect.top() + (rect.height() - 36 * s) / 2

    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)

    # Dotted arrow: columns of dots converging to the left.
    cy = 19.0
    for i in range(9):                     # i = 0 is the rightmost column
        x = 34.0 - i * 3.6
        rows = max(1, 8 - i)
        spacing = 3.9
        for r in range(rows):
            dy = (r - (rows - 1) / 2.0) * spacing
            centre = math.exp(-((dy / 7.5) ** 2))
            depth = math.exp(-(((i - 2.5) / 2.8) ** 2))
            radius = 0.45 + 1.25 * centre * depth
            alpha = int(120 + 135 * centre * depth)
            col = QColor(fg)
            col.setAlpha(alpha)
            p.setBrush(col)
            p.drawEllipse(QPointF(ox + x * s, oy + (cy + dy) * s), radius * s, radius * s)

    # Wordmark.
    font = QFont("Segoe UI")
    font.setWeight(QFont.Bold)
    font.setPixelSize(max(1, int(round(30 * s))))
    font.setLetterSpacing(QFont.PercentageSpacing, 98)
    p.setFont(font)
    fm = QFontMetricsF(font)
    baseline = oy + 29.5 * s
    x = ox + 42 * s
    for ch in "aktiv":
        if ch == "i":
            # stem only, dot drawn in the accent colour
            stem_w = fm.horizontalAdvance("ı")
            p.setPen(fg)
            p.drawText(QPointF(x, baseline), "ı")
            p.setPen(Qt.NoPen)
            p.setBrush(accent)
            p.drawEllipse(QPointF(x + stem_w / 2.0, baseline - fm.xHeight() - 5.2 * s), 2.3 * s, 2.3 * s)
            x += stem_w
        else:
            p.setPen(fg)
            p.drawText(QPointF(x, baseline), ch)
            x += fm.horizontalAdvance(ch)
    p.restore()


_SVG_RENDERER = None
_SVG_CHECKED = False


def logo_renderer():
    """Cached QSvgRenderer for aktiv_logo.svg, or None (-> drawn fallback)."""
    global _SVG_RENDERER, _SVG_CHECKED
    if not _SVG_CHECKED:
        _SVG_CHECKED = True
        svg_path = _find_logo_svg()
        if svg_path is not None:
            try:
                from PySide6.QtSvg import QSvgRenderer  # noqa: WPS433

                renderer = QSvgRenderer(str(svg_path))
                if renderer.isValid():
                    _SVG_RENDERER = renderer
            except Exception:
                _SVG_RENDERER = None
    return _SVG_RENDERER


def logo_aspect() -> float:
    renderer = logo_renderer()
    if renderer is not None:
        vb = renderer.viewBoxF()
        if vb.height() > 0:
            return vb.width() / vb.height()
    return 132 / 36.0


def paint_brand_logo(p: QPainter, rect: QRectF) -> None:
    """White logo fitted (aspect kept) and centred in ``rect``."""
    renderer = logo_renderer()
    if renderer is None:
        paint_logo(p, rect, QColor("#FFFFFF"), QColor(C.BRAND_ACCENT))
        return
    aspect = logo_aspect()
    w = min(rect.width(), rect.height() * aspect)
    h = w / aspect
    target = QRectF(rect.left() + (rect.width() - w) / 2, rect.top() + (rect.height() - h) / 2, w, h)
    renderer.render(p, target)


class LogoWidget(QWidget):
    """aktiv logo (white, for the brand-colour areas).

    Uses ``aktiv_logo.svg`` (official artwork) when present, otherwise a
    drawn stand-in."""

    def __init__(self, height: int = 34, on_dark: bool = True, parent=None):
        super().__init__(parent)
        self._on_dark = on_dark
        self.setFixedSize(int(round(height * logo_aspect())), height)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._on_dark or logo_renderer() is None:
            if logo_renderer() is None and not self._on_dark:
                paint_logo(p, QRectF(self.rect()), QColor(C.BRAND), QColor(C.BRAND_ACCENT))
            else:
                paint_brand_logo(p, QRectF(self.rect()))
        p.end()


class LogoBadge(QWidget):
    """Logo on its own brand-colour rounded tile - for white surfaces."""

    def __init__(self, height: int = 40, parent=None):
        super().__init__(parent)
        self.setFixedSize(int(height * 2.9), height)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(C.BRAND))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        paint_brand_logo(p, QRectF(self.rect()).adjusted(10, 8, -10, -8))
        p.end()


# ── Chips / pills ───────────────────────────────────────────────────────
def paint_chip(p: QPainter, rect: QRectF, text: str, kind: str, font: QFont,
               align_left: bool = True) -> None:
    fg, bg = CHIP_STYLES.get(kind, CHIP_STYLES["muted"])
    f = QFont(font)
    f.setPointSizeF(max(7.5, font.pointSizeF() - 1.2))
    f.setWeight(QFont.DemiBold)
    fm = QFontMetricsF(f)
    w = fm.horizontalAdvance(text) + 18
    h = 20.0
    x = rect.left() + 6 if align_left else rect.center().x() - w / 2
    y = rect.center().y() - h / 2
    pill = QRectF(x, y, min(w, rect.width() - 8), h)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(bg))
    p.drawRoundedRect(pill, h / 2, h / 2)
    p.setPen(QColor(fg))
    p.setFont(f)
    p.drawText(pill, Qt.AlignCenter, fm.elidedText(text, Qt.ElideRight, pill.width() - 12))
    p.restore()


def paint_warning_icon(p: QPainter, center: QPointF, size: float = 14, color: str = C.AMBER) -> None:
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    h = size
    path = QPainterPath(QPointF(center.x(), center.y() - h / 2))
    path.lineTo(QPointF(center.x() + h / 2 + 1, center.y() + h / 2))
    path.lineTo(QPointF(center.x() - h / 2 - 1, center.y() + h / 2))
    path.closeSubpath()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPath(path)
    p.setPen(QPen(QColor("#FFFFFF"), 1.6, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(center.x(), center.y() - h * 0.12), QPointF(center.x(), center.y() + h * 0.18))
    p.drawPoint(QPointF(center.x(), center.y() + h * 0.36))
    p.restore()


class Chip(QLabel):
    """Static pill label (e.g. "12 New")."""

    def __init__(self, text: str, kind: str = "muted", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.set_kind(kind)

    def set_kind(self, kind: str):
        fg, bg = CHIP_STYLES.get(kind, CHIP_STYLES["muted"])
        self.setStyleSheet(
            f"background: {bg}; color: {fg}; border-radius: 11px; padding: 3px 10px;"
            f"font-size: 9pt; font-weight: 600;"
        )


class TreeDelegate(QStyledItemDelegate):
    """Paints chip / issue cells in the parts tree and fixes row height."""

    ROW_HEIGHT = 34

    def sizeHint(self, option, index):  # noqa: N802
        size = super().sizeHint(option, index)
        return QSize(size.width(), self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        chip = index.data(CHIP_ROLE)
        issues = index.data(ISSUE_ROLE)
        if chip is None and issues is None:
            super().paint(painter, option, index)
            return
        # Background (selection / hover) via the style, without text.
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        widget = option.widget
        style = widget.style() if widget else None
        if style is not None:
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)
        if chip is not None:
            text, kind = chip
            paint_chip(painter, QRectF(option.rect), text, kind, option.font)
        elif issues:
            paint_warning_icon(painter, QPointF(option.rect.center()), 13)


# ── Banners ─────────────────────────────────────────────────────────────
class Banner(QFrame):
    """Inline message box: info / ok / warn / error, with optional action."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("banner", "info")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label("", wrap=True)
        self.title.setStyleSheet("font-weight: 600;")
        self.body = label("", wrap=True)
        col.addWidget(self.title)
        col.addWidget(self.body)
        lay.addLayout(col, 1)
        self.action = button("", variant="link")
        self.action.setVisible(False)
        lay.addWidget(self.action, 0, Qt.AlignTop)
        self._action_cb = None
        self.action.clicked.connect(self._on_action)
        self.setVisible(False)

    def _on_action(self):
        if self._action_cb:
            self._action_cb()

    def show_message(self, kind: str, title: str, body: str = "",
                     action_text: str = "", action_cb: Optional[Callable] = None):
        colors = {"info": C.BLUE, "ok": C.GREEN, "warn": C.AMBER, "error": C.RED}
        icons = {"info": "search", "ok": "check", "warn": "warning", "error": "warning"}
        color = colors.get(kind, C.BLUE)
        self.setProperty("banner", kind)
        repolish(self)
        self.icon.setPixmap(make_icon(icons.get(kind, "check"), color, 16).pixmap(16, 16))
        self.title.setText(title)
        self.title.setStyleSheet(f"font-weight: 600; color: {color if kind != 'info' else C.INK};")
        self.title.setVisible(bool(title))
        self.body.setText(body)
        self.body.setVisible(bool(body))
        self.action.setText(action_text)
        self.action.setVisible(bool(action_text))
        self._action_cb = action_cb
        self.setVisible(True)

    def clear(self):
        self.setVisible(False)


# ── KPI tile ────────────────────────────────────────────────────────────
class StatTile(QFrame):
    def __init__(self, caption: str, value: str = "0", color: str = C.INK,
                 note: str = "", parent=None):
        super().__init__(parent)
        self.setProperty("card", True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(2)
        self.caption = label(caption, "muted")
        self.value = label(value, "kpi")
        self.value.setStyleSheet(f"color: {color};")
        self.note = label(note, "small", wrap=True)
        self.note.setVisible(bool(note))
        lay.addWidget(self.caption)
        lay.addWidget(self.value)
        lay.addWidget(self.note)
        lay.addStretch(1)

    def set(self, value, note: str = ""):
        self.value.setText(str(value))
        self.note.setText(note)
        self.note.setVisible(bool(note))


# ── Wizard sidebar ──────────────────────────────────────────────────────
class _StepBadge(QWidget):
    def __init__(self, number: int, parent=None):
        super().__init__(parent)
        self.number = number
        self.state = "pending"  # done | active | pending
        self.setFixedSize(28, 28)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1, 1, 26, 26)
        if self.state == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawEllipse(r)
            p.setPen(QPen(QColor("#FFFFFF"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(8.5, 14.5)); path.lineTo(QPointF(12.5, 18.3)); path.lineTo(QPointF(19.5, 10))
            p.drawPath(path)
        elif self.state == "active":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(r)
            f = QFont(self.font()); f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(C.BRAND))
            p.drawText(r, Qt.AlignCenter, str(self.number))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 110), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setPen(QColor(255, 255, 255, 170))
            p.drawText(r, Qt.AlignCenter, str(self.number))
        p.end()


class StepItem(QFrame):
    clicked = Signal(int)

    def __init__(self, index: int, title: str, subtitle: str = "", clickable: bool = True, parent=None):
        super().__init__(parent)
        self.index = index
        self.clickable = clickable
        self.setObjectName("StepItem")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(12)
        self.badge = _StepBadge(index + 1)
        lay.addWidget(self.badge, 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label(title)
        self.subtitle = label(subtitle)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        lay.addLayout(col, 1)
        if clickable:
            self.setCursor(Qt.PointingHandCursor)
        self.set_state("pending")

    def set_state(self, state: str):
        self.badge.state = state
        self.badge.update()
        active = state == "active"
        self.setStyleSheet(
            "QFrame#StepItem { border-radius: 8px; background: %s; }"
            % ("rgba(255,255,255,0.14)" if active else "transparent")
        )
        alpha = "1.0" if state != "pending" else "0.75"
        self.title.setStyleSheet(f"color: rgba(255,255,255,{alpha}); font-weight: 600; font-size: 10pt;")
        self.subtitle.setStyleSheet("color: rgba(255,255,255,0.62); font-size: 8.5pt;")

    def set_subtitle(self, text: str):
        self.subtitle.setText(text)

    def mousePressEvent(self, event):  # noqa: N802
        if self.clickable and event.button() == Qt.LeftButton:
            self.clicked.emit(self.index)
        super().mousePressEvent(event)


class StepSidebar(QFrame):
    step_clicked = Signal(int)

    def __init__(self, steps: Iterable[tuple], parent=None):
        """``steps``: iterable of (title, subtitle, clickable)."""
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(248)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 22, 18, 18)
        lay.setSpacing(4)
        logo_row = QHBoxLayout()
        logo_row.setContentsMargins(6, 0, 0, 0)
        logo_row.addWidget(LogoWidget(34, on_dark=True))
        logo_row.addStretch(1)
        lay.addLayout(logo_row)
        tagline = label("Inventor → Odoo Connector")
        tagline.setStyleSheet("color: rgba(255,255,255,0.65); font-size: 8.5pt; padding-left: 8px;")
        lay.addWidget(tagline)
        lay.addSpacing(26)
        self.items: List[StepItem] = []
        for i, (title, subtitle, clickable) in enumerate(steps):
            item = StepItem(i, title, subtitle, clickable)
            item.clicked.connect(self.step_clicked.emit)
            self.items.append(item)
            lay.addWidget(item)
        lay.addStretch(1)
        self.footer = QVBoxLayout()
        lay.addLayout(self.footer)

    def set_active(self, index: int, done: Iterable[int] = ()):
        done = set(done)
        for item in self.items:
            if item.index == index:
                item.set_state("active")
            elif item.index in done:
                item.set_state("done")
            else:
                item.set_state("pending")


class SidebarInfo(QFrame):
    """Small translucent card at the bottom of the sidebar."""

    def __init__(self, title: str, lines: Iterable[str], parent=None, thumb: bool = False):
        super().__init__(parent)
        self.setObjectName("SidebarInfo")
        self.setStyleSheet("QFrame#SidebarInfo { background: rgba(255,255,255,0.09); border-radius: 8px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(3)
        self.thumb = None
        if thumb:
            self.thumb = PartThumb(height=120)
            self.thumb.bg = "#FFFFFF"
            self.thumb.set_kind(True, "")
            lay.addWidget(self.thumb)
            lay.addSpacing(6)
        t = label(title)
        t.setStyleSheet("color: #FFFFFF; font-weight: 600;")
        t.setWordWrap(True)
        lay.addWidget(t)
        for line in lines:
            l = label(line, wrap=True)
            l.setStyleSheet("color: rgba(255,255,255,0.65); font-size: 8.5pt;")
            lay.addWidget(l)


# ── Status bar ──────────────────────────────────────────────────────────
class StatusDot(QWidget):
    def __init__(self, color: str = C.GREEN, parent=None):
        super().__init__(parent)
        self.color = color
        self.setFixedSize(10, 10)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.color))
        p.drawEllipse(QRectF(1, 1, 8, 8))
        p.end()


class ConnectionStatusBar(QFrame):
    def __init__(self, connected_text: str, right_text: str = "", parent=None):
        super().__init__(parent)
        self.setProperty("bar", "status")
        self.setFixedHeight(30)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(8)
        self.dot = StatusDot(C.GREEN)
        lay.addWidget(self.dot)
        self.text = label(connected_text)
        lay.addWidget(self.text)
        lay.addStretch(1)
        self.right = label(right_text)
        lay.addWidget(self.right)
        self.log_button = button("View log", variant="link", size="sm")
        self.log_button.setStyleSheet("font-size: 9pt;")
        lay.addWidget(self.log_button)


# ── Part thumbnail placeholder ──────────────────────────────────────────
class PartThumb(QWidget):
    """Neutral illustration used until a real thumbnail is available."""

    def __init__(self, parent=None, height: int = 112):
        super().__init__(parent)
        self.is_assembly = False
        self.ext = ""
        self.pixmap: Optional[QPixmap] = None
        self.loading = False
        self.bg = "#F1F2F7"
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(height)

    def set_kind(self, is_assembly: bool, ext: str):
        self.is_assembly = is_assembly
        self.ext = ext
        self.pixmap = None
        self.update()

    def set_pixmap(self, pixmap: Optional[QPixmap]):
        self.pixmap = pixmap if pixmap is not None and not pixmap.isNull() else None
        self.loading = False
        self.update()

    def set_loading(self, loading: bool):
        self.loading = loading
        self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#F1F2F7"))
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.fillPath(path, QColor(self.bg))
        if self.pixmap is not None:
            p.setClipPath(path)
            p.fillPath(path, QColor("#FFFFFF"))
            area = r.adjusted(8, 8, -8, -8)
            pm = self.pixmap
            scaled = pm.size().scaled(area.size().toSize(), Qt.KeepAspectRatio)
            target = QRectF(area.center().x() - scaled.width() / 2, area.center().y() - scaled.height() / 2,
                            scaled.width(), scaled.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(target, pm, QRectF(pm.rect()))
            p.setClipping(False)
            p.setPen(QPen(QColor(C.LINE), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
            p.end()
            return
        cx, cy = r.center().x(), r.center().y() - 6
        # isometric cube(s)
        def cube(x, y, s, top, left, right):
            t = QPainterPath(QPointF(x, y - s)); t.lineTo(QPointF(x + s, y - s / 2)); t.lineTo(QPointF(x, y))
            t.lineTo(QPointF(x - s, y - s / 2)); t.closeSubpath()
            l = QPainterPath(QPointF(x - s, y - s / 2)); l.lineTo(QPointF(x, y)); l.lineTo(QPointF(x, y + s))
            l.lineTo(QPointF(x - s, y + s / 2)); l.closeSubpath()
            rr = QPainterPath(QPointF(x + s, y - s / 2)); rr.lineTo(QPointF(x, y)); rr.lineTo(QPointF(x, y + s))
            rr.lineTo(QPointF(x + s, y + s / 2)); rr.closeSubpath()
            p.fillPath(t, QColor(top)); p.fillPath(l, QColor(left)); p.fillPath(rr, QColor(right))
        if self.is_assembly:
            cube(cx - 22, cy + 14, 18, "#CDD3EC", "#97A2D3", "#B3BBE0")
            cube(cx + 22, cy + 14, 18, "#D7DAE4", "#A7ADBE", "#BFC4D2")
            cube(cx, cy - 6, 20, "#B6BFE6", C.BRAND_ACCENT, "#A4AEDD")
        else:
            cube(cx, cy + 4, 28, "#D7DAE4", "#A7ADBE", "#BFC4D2")
        f = QFont(self.font()); f.setPointSizeF(8); f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(C.MUTED))
        if self.ext:
            p.drawText(r.adjusted(0, 0, -10, -8), Qt.AlignRight | Qt.AlignBottom, self.ext.upper().lstrip("."))
        if self.loading:
            p.drawText(r.adjusted(10, 0, 0, -8), Qt.AlignLeft | Qt.AlignBottom, "Loading preview…")
        p.end()


# ── Login brand panel ───────────────────────────────────────────────────
class FeatureRow(QWidget):
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
        lay.setSpacing(10)
        badge = QLabel()
        badge.setFixedSize(22, 22)
        pm = QPixmap(66, 66)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 46))
        p.drawEllipse(QRectF(0, 0, 66, 66))
        p.setPen(QPen(QColor("#FFFFFF"), 6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(20, 34)); path.lineTo(QPointF(29, 43)); path.lineTo(QPointF(46, 24))
        p.drawPath(path)
        p.end()
        pm.setDevicePixelRatio(3)
        badge.setPixmap(pm)
        lay.addWidget(badge)
        t = label(text)
        t.setStyleSheet("color: #FFFFFF; font-size: 10pt;")
        lay.addWidget(t, 1)


_HERO_NAMES = ("login_hero.png", "login_hero.webp", "login_hero.jpg", "login_hero.jpeg")


def _find_login_hero() -> Optional[Path]:
    for folder in (_MODULE_DIR, _MODULE_DIR.parent / "assets"):
        for name in _HERO_NAMES:
            candidate = folder / name
            if candidate.exists():
                return candidate
    return None


class BrandArt(QWidget):
    """Login brand-panel picture.

    Shows ``login_hero.png`` (a 3D render of a model - ideally a PNG with a
    transparent background) from ``tray_odoo_app/`` or ``assets/``. An
    image without transparency is shown on a rounded white card. Falls
    back to a drawn isometric illustration when no file is present.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hero: Optional[QPixmap] = None
        self.slideshow = None
        from .gallery import Gallery, Slideshow  # noqa: WPS433 (avoid import cycle)

        if len(Gallery.instance()):
            self.slideshow = Slideshow(parent=self)
            self.slideshow.changed.connect(self.update)
            self.slideshow._hold.timeout.connect(self.update)
            self.setFixedSize(248, 262)
            return
        path = _find_login_hero()
        if path is not None:
            pm = QPixmap(str(path))
            if not pm.isNull():
                self.hero = pm
        self.setFixedSize(248, 230 if self.hero is not None else 196)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.slideshow is not None:
            self._paint_gallery(p)
            p.end()
            return
        if self.hero is not None:
            self._paint_hero(p)
            p.end()
            return
        self._paint_drawn(p)

    def _paint_gallery(self, p: QPainter):
        from .gallery import paint_model  # noqa: WPS433

        r = QRectF(self.rect())
        paint_model(p, QRectF(r.left(), r.top(), r.width(), r.height() - 44), self.slideshow)
        item = self.slideshow.current
        if item is None:
            return
        f = QFont(self.font()); f.setPointSizeF(10); f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 235))
        p.drawText(QRectF(r.left(), r.bottom() - 40, r.width(), 20), Qt.AlignHCenter, item.title)
        f2 = QFont(self.font()); f2.setPointSizeF(8.5)
        p.setFont(f2)
        p.setPen(QColor(255, 255, 255, 150))
        if item.category:
            p.drawText(QRectF(r.left(), r.bottom() - 20, r.width(), 18), Qt.AlignHCenter, item.category)

    def _paint_hero(self, p: QPainter):
        r = QRectF(self.rect())
        pm = self.hero
        opaque = not pm.hasAlphaChannel()
        area = r.adjusted(10, 10, -10, -10) if opaque else r
        if opaque:
            path = QPainterPath()
            path.addRoundedRect(r, 14, 14)
            p.fillPath(path, QColor("#FFFFFF"))
            p.setClipPath(path)
        scaled = pm.size().scaled(area.size().toSize(), Qt.KeepAspectRatio)
        target = QRectF(area.center().x() - scaled.width() / 2, area.center().y() - scaled.height() / 2,
                        scaled.width(), scaled.height())
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(target, pm, QRectF(pm.rect()))

    def _paint_drawn(self, p: QPainter):
        # dotted motif (echoes the logo mark)
        p.setPen(Qt.NoPen)
        for i in range(9):
            x = 214 - i * 13
            rows = max(1, 8 - i)
            for r in range(rows):
                dy = (r - (rows - 1) / 2.0) * 13
                a = int(30 + 60 * math.exp(-((dy / 30) ** 2)) * math.exp(-(((i - 2.5) / 3) ** 2)))
                p.setBrush(QColor(255, 255, 255, a))
                rad = 1.5 + 3 * math.exp(-((dy / 28) ** 2)) * math.exp(-(((i - 2.5) / 3) ** 2))
                p.drawEllipse(QPointF(x, 64 + dy), rad, rad)

        def cube(x, y, s, alpha_top, alpha_left, alpha_right):
            t = QPainterPath(QPointF(x, y - s)); t.lineTo(QPointF(x + s, y - s / 2)); t.lineTo(QPointF(x, y))
            t.lineTo(QPointF(x - s, y - s / 2)); t.closeSubpath()
            l = QPainterPath(QPointF(x - s, y - s / 2)); l.lineTo(QPointF(x, y)); l.lineTo(QPointF(x, y + s))
            l.lineTo(QPointF(x - s, y + s / 2)); l.closeSubpath()
            rr = QPainterPath(QPointF(x + s, y - s / 2)); rr.lineTo(QPointF(x, y)); rr.lineTo(QPointF(x, y + s))
            rr.lineTo(QPointF(x + s, y + s / 2)); rr.closeSubpath()
            p.fillPath(t, QColor(255, 255, 255, alpha_top))
            p.fillPath(l, QColor(255, 255, 255, alpha_left))
            p.fillPath(rr, QColor(255, 255, 255, alpha_right))

        cube(70, 150, 34, 70, 40, 55)
        cube(150, 150, 34, 70, 40, 55)
        cube(110, 118, 40, 235, 150, 195)
        # accent pin
        p.setBrush(QColor(C.BRAND_ACCENT))
        p.drawEllipse(QPointF(110, 96), 7, 4)
        p.end()

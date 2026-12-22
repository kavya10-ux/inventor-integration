"""Mapping preview & editor - three panels.

    ┌ Inventor properties ┐┌──── current mapping (canvas) ────┐┌ Odoo fields ┐
    │ search, multi-select, ││ property ●━━━━━━━━━━━━━━● field  ││ search,      │
    │ drag into the centre  ││ pending  ●┅┅┅┅┅[ drop field ]    ││ compatible   │
    └───────────────────────┘└──────────────────────────────────┘└ highlighted ─┘

Ways to create a mapping (all keep the same validation as the page):
* drag one or more Inventor properties into the centre -> "pending"
  cards; the Odoo list then shows only compatible fields on top. Finish by
  dragging an Odoo field onto the pending slot, or double-click it;
* drag properties straight onto an Odoo card already in the centre;
* the other way round: drag Odoo field(s) into the centre (pending fields)
  and drop / double-click an Inventor property to fill them;
* inside the centre: drag a property card onto an Odoo card, or drag the
  Odoo end of a line to another field (re-link).
Click a line or right-click a card for change / remove. Ctrl+Z undoes,
Esc cancels the selected pending item, Save mapping saves.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath, QPen,
                           QShortcut)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .mapping_rules import TYPE_LABELS, ConversionError, convert_value, is_blocked, kind_fits
from .property_labels import display_value, english_label
from .theme import C
from .ui_widgets import Chip, button, label, make_icon

MIME_PROPS = "application/x-aktiv-sw-properties"
MIME_FIELDS = "application/x-aktiv-odoo-fields"
SLOT = "__slot__:"

# Canvas layout
MARGIN = 22
LEFT_W = 240
RIGHT_W = 260
CARD_H = 56
CARD_GAP = 10
GROUP_HEAD = 32
GROUP_PAD = 10
GROUP_GAP = 20
MIN_MIDDLE = 150

STATUS_COLORS = {
    "saved": C.GREEN,
    "unsaved": C.BLUE,
    "problem": C.RED,
    "builtin": "#9AA0B4",
    "missing": "#C5C9D6",
    "pending": C.BRAND_ACCENT,
}

FIELD_GROUPS = [
    ("Product info", {"name", "default_code", "barcode", "description", "description_sale",
                      "description_purchase", "description_picking", "categ_id"}),
    ("Physical", {"weight", "volume", "weight_uom_name", "volume_uom_name", "hs_code"}),
    ("Price & cost", {"standard_price", "list_price"}),
    ("Vendors", set()),          # every "seller_ids.*" path
    ("Bill of Materials", set()),  # every "bom_material.*" path
]
PENDING_GROUP = "New - finish the link"
GROUP_TINTS = {
    PENDING_GROUP: ("#FFF8EC", C.AMBER),
    "Built-in part data": ("#EEF0F5", "#9AA0B4"),
    "Mapped properties": (C.BRAND_SOFT, C.BRAND),
    "Product info": (C.GREEN_SOFT, C.GREEN),
    "Physical": (C.BLUE_SOFT, C.BLUE),
    "Price & cost": (C.AMBER_SOFT, C.AMBER),
    "Vendors": ("#E9F6F4", "#0F7B6C"),
    "Bill of Materials": ("#F3EEFB", "#7A4FC0"),
    "Other fields": ("#F3EEFB", "#7A4FC0"),
}

# Default (always-sent) links: Description -> Name, Part No -> Internal reference.
BUILTIN = [
    ("__description", "Description", "Built-in · from the part", "name"),
    ("__part_number", "Part No", "Built-in · from the part", "default_code"),
]
BUILTIN_FIELDS = {b[3] for b in BUILTIN}


def _short(text, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _field_group(fname: str) -> str:
    if fname.startswith("seller_ids."):
        return "Vendors"
    if fname.startswith("bom_material.") or fname.startswith("bom_operation_"):
        return "Bill of Materials"
    for name, members in FIELD_GROUPS:
        if fname in members:
            return name
    return "Other fields"


def _keys_from_mime(md: QMimeData) -> Tuple[str, List[str]]:
    for kind, mime in (("props", MIME_PROPS), ("fields", MIME_FIELDS)):
        if md.hasFormat(mime):
            raw = bytes(md.data(mime)).decode("utf-8")
            return kind, [k for k in raw.split("\n") if k]
    return "", []


@dataclass
class Card:
    side: str            # "left" | "right"
    key: str             # property / field name, or SLOT + other key
    title: str
    sub: str
    badge: str = ""
    group: str = ""
    muted: bool = False
    locked: bool = False
    tooltip: str = ""
    draggable: bool = False      # left property card that can be linked
    mapped_by: str = ""          # right card: property mapped to it
    pending: bool = False
    removable: bool = False      # shows a ✕ on hover / can be dragged to the remove zone
    rect: QRectF = field(default_factory=QRectF)

    @property
    def is_slot(self) -> bool:
        return self.key.startswith(SLOT)

    @property
    def slot_for(self) -> str:
        return self.key[len(SLOT):] if self.is_slot else ""


@dataclass
class Link:
    src: str
    dst: str
    status: str          # saved | unsaved | problem | builtin | pending
    dashed: bool = False
    flowing: bool = True
    tooltip: str = ""
    path: Optional[QPainterPath] = None


# ── Side lists (search + multi-select + drag) ───────────────────────────
class _DragList(QListWidget):
    drag_started = Signal(list)
    drag_finished = Signal()

    def __init__(self, mime: str, parent=None):
        super().__init__(parent)
        self.mime = mime
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setStyleSheet(
            f"QListWidget {{ border: 1px solid {C.LINE}; border-radius: 6px; background: {C.CARD}; outline: none; }}"
            f"QListWidget::item {{ padding: 6px 8px; border-radius: 4px; }}"
            f"QListWidget::item:hover {{ background: {C.BRAND_SOFT}; }}"
            f"QListWidget::item:selected {{ background: {C.BRAND_SOFT}; color: {C.INK}; "
            f"border: 1px solid {C.BRAND_ACCENT}; }}"
        )

    def selected_keys(self) -> List[str]:
        return [it.data(Qt.UserRole) for it in self.selectedItems()
                if it.data(Qt.UserRole) and (it.flags() & Qt.ItemIsEnabled)]

    def mimeTypes(self):  # noqa: N802
        return [self.mime]

    def mimeData(self, items):  # noqa: N802
        keys = [it.data(Qt.UserRole) for it in items if it.data(Qt.UserRole)]
        md = QMimeData()
        md.setData(self.mime, "\n".join(keys).encode("utf-8"))
        return md

    def startDrag(self, actions):  # noqa: N802
        self.drag_started.emit(self.selected_keys())
        try:
            super().startDrag(Qt.CopyAction)
        finally:
            self.drag_finished.emit()


class PalettePanel(QFrame):
    """Title, hint, search box and a draggable multi-select list.
    Entries: {key, title, subtitle, enabled, tooltip, strong} or {header}."""

    selection_changed = Signal(list)
    activated = Signal(str)

    def __init__(self, title: str, hint: str, mime: str, parent=None):
        super().__init__(parent)
        self.setObjectName("Palette")
        self.setStyleSheet(f"#Palette {{ background: {C.CARD}; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        lay.addWidget(label(title, "section"))
        self.hint = label(hint, "small", wrap=True)
        lay.addWidget(self.hint)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…")
        self.search.addAction(make_icon("search", C.MUTED), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        lay.addWidget(self.search)
        self.list = _DragList(mime)
        self.list.itemSelectionChanged.connect(lambda: self.selection_changed.emit(self.list.selected_keys()))
        self.list.itemDoubleClicked.connect(self._on_activate)
        lay.addWidget(self.list, 1)
        self.footer = label("", "small", wrap=True)
        lay.addWidget(self.footer)
        self._entries: List[dict] = []

    def set_entries(self, entries: List[dict]):
        selected = set(self.list.selected_keys())
        scroll = self.list.verticalScrollBar().value()
        self.list.blockSignals(True)
        self.list.clear()
        self._entries = entries
        hf = QFont(self.font())
        hf.setBold(True)
        hf.setPointSizeF(max(7.5, hf.pointSizeF() - 1))
        bold = QFont(self.font())
        bold.setBold(True)
        for i, e in enumerate(entries):
            if e.get("header"):
                it = QListWidgetItem(e["header"].upper())
                it.setFlags(Qt.NoItemFlags)
                it.setFont(hf)
                it.setForeground(QColor(e.get("color") or C.MUTED))
            else:
                it = QListWidgetItem(e["title"] + (f"\n{e['subtitle']}" if e.get("subtitle") else ""))
                it.setData(Qt.UserRole, e["key"])
                if e.get("enabled", True):
                    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
                else:
                    it.setFlags(Qt.NoItemFlags)
                if e.get("strong"):
                    it.setFont(bold)
                    it.setForeground(QColor(C.BRAND))
                elif e.get("dim"):
                    it.setForeground(QColor("#A3A8B8"))
                if e.get("tooltip"):
                    it.setToolTip(e["tooltip"])
            it.setData(Qt.UserRole + 1, i)
            self.list.addItem(it)
            if e.get("key") in selected and e.get("enabled", True):
                it.setSelected(True)
        self.list.blockSignals(False)
        self._filter(self.search.text())
        self.list.verticalScrollBar().setValue(scroll)

    def _filter(self, text: str):
        q = (text or "").strip().lower()
        header_row, header_has = None, False
        for row in range(self.list.count()):
            it = self.list.item(row)
            e = self._entries[it.data(Qt.UserRole + 1)]
            if e.get("header"):
                if header_row is not None:
                    self.list.item(header_row).setHidden(not header_has)
                header_row, header_has = row, False
                continue
            hay = f"{e.get('title', '')} {e.get('subtitle', '')} {e.get('key', '')}".lower()
            show = not q or q in hay
            it.setHidden(not show)
            header_has = header_has or show
        if header_row is not None:
            self.list.item(header_row).setHidden(not header_has)

    def _on_activate(self, item: QListWidgetItem):
        key = item.data(Qt.UserRole)
        if key and item.flags() & Qt.ItemIsEnabled:
            self.activated.emit(key)


# ── Centre canvas ───────────────────────────────────────────────────────
class MapCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.left: List[Card] = []
        self.right: List[Card] = []
        self.links: List[Link] = []
        self.groups: List[tuple] = []
        self.phase = 0.0
        self.hover_link: Optional[Link] = None
        self.selected_key: str = ""
        self.setMinimumWidth(MARGIN * 2 + LEFT_W + RIGHT_W + MIN_MIDDLE + 2 * GROUP_PAD)
        # Callbacks (set by the window)
        self.can_drop: Callable[[str, str], Tuple[bool, str]] = lambda prop, fname: (False, "")
        self.on_connect: Callable[[str, str], None] = lambda prop, fname: None
        self.on_link_click: Callable[[Link, QPoint], None] = lambda link, gpos: None
        self.on_card_menu: Callable[[Card, QPoint], None] = lambda card, gpos: None
        self.on_card_click: Callable[[Card, bool], None] = lambda card, close_hit: None
        self.on_card_remove: Callable[[Card], None] = lambda card: None
        self.on_remove_key: Callable[[str], None] = lambda key: None
        self.hover_card_key = ""
        self.over_remove = False
        self._press_close: Optional[Card] = None
        self.on_external_drop: Callable[[str, List[str], Optional[Card]], None] = lambda k, keys, c: None
        self.external_ok: Callable[[str, List[str], Optional[Card]], bool] = lambda k, keys, c: False
        # Internal drag (card -> card)
        self._press_pos: Optional[QPointF] = None
        self._press_card: Optional[Card] = None
        self._press_link: Optional[Link] = None
        self.drag_src = ""
        self.drag_from: Optional[QPointF] = None
        self.drag_pos: Optional[QPointF] = None
        self.dragging = False
        self.drop_target: Optional[Card] = None
        # External drag (from the side lists)
        self.ext_kind = ""
        self.ext_keys: List[str] = []
        self.ext_active = False

    # Layout -------------------------------------------------------------
    def set_model(self, left: List[Card], right: List[Card], links: List[Link]):
        self.left, self.right, self.links = left, right, links
        self.hover_link = None
        self._reset_drag()
        self._layout()
        self.update()

    def _stack(self, cards: List[Card], x: float, w: float, side: str) -> float:
        y = MARGIN
        current = None
        group_top = 0.0
        for card in cards:
            if card.group != current:
                if current is not None:
                    self.groups.append((side, current, QRectF(x - GROUP_PAD, group_top, w + 2 * GROUP_PAD,
                                                              y - group_top - CARD_GAP + GROUP_PAD)))
                    y += GROUP_GAP
                current = card.group
                group_top = y
                y += GROUP_HEAD
            card.rect = QRectF(x, y, w, CARD_H)
            y += CARD_H + CARD_GAP
        if current is not None:
            self.groups.append((side, current, QRectF(x - GROUP_PAD, group_top, w + 2 * GROUP_PAD,
                                                      y - group_top - CARD_GAP + GROUP_PAD)))
        return y + MARGIN

    def _layout(self):
        self.groups = []
        width = max(self.width(), self.minimumWidth())
        lx = MARGIN + GROUP_PAD
        rx = width - MARGIN - GROUP_PAD - RIGHT_W
        h1 = self._stack(self.left, lx, LEFT_W, "left")
        h2 = self._stack(self.right, rx, RIGHT_W, "right")
        self.setMinimumHeight(int(max(h1, h2, 320)))
        by_key = {("left", c.key): c for c in self.left}
        by_key.update({("right", c.key): c for c in self.right})
        for link in self.links:
            a = by_key.get(("left", link.src))
            b = by_key.get(("right", link.dst))
            if a is None or b is None:
                link.path = None
                continue
            p1 = QPointF(a.rect.right(), a.rect.center().y())
            p2 = QPointF(b.rect.left(), b.rect.center().y())
            dx = max(50.0, (p2.x() - p1.x()) * 0.5)
            path = QPainterPath(p1)
            path.cubicTo(QPointF(p1.x() + dx, p1.y()), QPointF(p2.x() - dx, p2.y()), p2)
            link.path = path

    def resizeEvent(self, event):  # noqa: N802
        self._layout()
        super().resizeEvent(event)

    def tick(self):
        self.phase = (self.phase + 0.012) % 1.0
        self.update()

    # Painting -----------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(C.BG))

        if not self.left and not self.right:
            p.setPen(QColor(C.MUTED))
            p.drawText(self.rect().adjusted(40, 0, -40, 0), Qt.AlignCenter | Qt.TextWordWrap,
                       "No mappings yet.\nDrag Inventor properties from the left list into this area.")

        head_font = QFont(self.font())
        head_font.setBold(True)
        head_font.setPointSizeF(self.font().pointSizeF() + 0.5)
        for _side, name, rect in self.groups:
            fill, ink = GROUP_TINTS.get(name, ("#F6F7FA", C.MUTED))
            fc = QColor(fill)
            fc.setAlpha(150)
            p.setBrush(fc)
            p.setPen(QPen(QColor(ink), 1.2, Qt.DashLine))
            p.drawRoundedRect(rect, 10, 10)
            p.setFont(head_font)
            p.setPen(QColor(ink))
            p.drawText(QRectF(rect.left() + GROUP_PAD, rect.top() + 5, rect.width(), GROUP_HEAD - 8),
                       Qt.AlignLeft | Qt.AlignVCenter, name)

        for link in self.links:
            if link.path is None:
                continue
            if link.status == "pending":
                color = QColor(STATUS_COLORS["pending"])
            elif link.dashed:
                color = QColor(STATUS_COLORS["missing"])
            else:
                color = QColor(STATUS_COLORS.get(link.status, C.MUTED))
            if link.status == "builtin" and not link.dashed:
                color.setAlpha(170)
            pen = QPen(color, 3.0 if link is self.hover_link else 2.0)
            if link.dashed or link.status == "pending":
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(link.path)

        for i, link in enumerate(self.links):
            if link.path is None or link.dashed or not link.flowing or link.status == "pending":
                continue
            color = QColor(STATUS_COLORS.get(link.status, C.MUTED))
            p.setPen(Qt.NoPen)
            for k in range(3):
                t = (self.phase + k / 3.0 + i * 0.07) % 1.0
                pt = link.path.pointAtPercent(t)
                fade = math.sin(math.pi * t)
                c = QColor(color)
                c.setAlpha(int(90 + 165 * fade))
                p.setBrush(c)
                r = 3.2 + 1.3 * fade
                p.drawEllipse(pt, r, r)

        title_font = QFont(self.font())
        title_font.setBold(True)
        sub_font = QFont(self.font())
        sub_font.setPointSizeF(max(7.5, self.font().pointSizeF() - 1))
        badge_font = QFont(sub_font)
        badge_font.setBold(True)

        linked_left = {l.src for l in self.links if l.path is not None}
        linked_right = {l.dst for l in self.links if l.path is not None}
        for card in self.left + self.right:
            r = card.rect
            if card.is_slot:
                # Empty slot: dashed box with a cancel ✕
                p.setPen(QPen(QColor(C.AMBER), 1.4, Qt.DashLine))
                p.setBrush(QColor("#FFFDF7"))
                p.drawRoundedRect(r, 8, 8)
                p.setFont(title_font)
                p.setPen(QColor(C.AMBER))
                p.drawText(r.adjusted(12, 0, -34, 0), Qt.AlignLeft | Qt.AlignVCenter, card.title)
                p.setFont(sub_font)
                p.setPen(QColor(C.MUTED))
                p.drawText(QRectF(r.right() - 30, r.top(), 24, r.height()), Qt.AlignCenter, "✕")
            else:
                p.save()
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 18))
                p.drawRoundedRect(r.translated(0, 2), 8, 8)
                p.restore()
                border = QColor(C.AMBER) if card.pending else QColor(C.LINE)
                p.setPen(QPen(border, 1.4 if card.pending else 1))
                p.setBrush(QColor("#FFFFFF" if not card.muted else "#FAFAFC"))
                p.drawRoundedRect(r, 8, 8)
                badge_w = 0
                if card.badge:
                    fm = QFontMetrics(badge_font)
                    badge_w = fm.horizontalAdvance(card.badge) + 14
                    br = QRectF(r.right() - badge_w - 10, r.center().y() - 10, badge_w, 20)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(C.SLATE_SOFT))
                    p.drawRoundedRect(br, 10, 10)
                    p.setFont(badge_font)
                    p.setPen(QColor(C.SLATE))
                    p.drawText(br, Qt.AlignCenter, card.badge)
                    badge_w += 10
                text_w = r.width() - 22 - badge_w
                p.setFont(title_font)
                p.setPen(QColor(C.MUTED if card.muted else C.INK))
                title = ("🔒 " if card.locked else "") + card.title
                p.drawText(QRectF(r.left() + 11, r.top() + 7, text_w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                           QFontMetrics(title_font).elidedText(title, Qt.ElideRight, int(text_w)))
                p.setFont(sub_font)
                p.setPen(QColor(C.MUTED))
                p.drawText(QRectF(r.left() + 11, r.top() + 29, text_w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                           QFontMetrics(sub_font).elidedText(card.sub, Qt.ElideRight, int(text_w)))
            if card.key == self.selected_key:
                p.setPen(QPen(QColor(C.BRAND), 2.2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(-2, -2, 2, 2), 10, 10)
            if card.side == "left" and card.key in linked_left and not card.is_slot:
                self._port(p, QPointF(r.right(), r.center().y()))
            if card.side == "right" and card.key in linked_right and not card.is_slot:
                self._port(p, QPointF(r.left(), r.center().y()))

        # While dragging: fade what can't take the dragged item.
        if self.dragging or self.ext_active:
            for card in self.left + self.right:
                ok = self._compatible(card)
                if ok is None:
                    continue
                if not ok:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(245, 246, 250, 190))
                    p.drawRoundedRect(card.rect, 8, 8)
                else:
                    p.setPen(QPen(QColor(C.BRAND), 2.6 if card is self.drop_target else 1.4))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(card.rect.adjusted(-1, -1, 1, 1), 9, 9)
        if self.ext_active and self.drop_target is None:
            p.setPen(QPen(QColor(C.BRAND), 2, Qt.DashLine))
            p.setBrush(QColor(234, 237, 248, 70))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(6, 6, -6, -6), 12, 12)
            p.setPen(QColor(C.BRAND))
            n = len(self.ext_keys)
            what = "propert" + ("ies" if n != 1 else "y") if self.ext_kind == "props" else \
                   "field" + ("s" if n != 1 else "")
            p.drawText(QRectF(self.rect()).adjusted(0, 0, 0, -14), Qt.AlignBottom | Qt.AlignHCenter,
                       f"Drop to add {n} {what} - or drop onto a highlighted card to link directly")

        if self.dragging and self.drag_from is not None and self.drag_pos is not None:
            end = self.drag_pos
            if self.drop_target is not None:
                end = QPointF(self.drop_target.rect.left(), self.drop_target.rect.center().y())
            dx = max(50.0, abs(end.x() - self.drag_from.x()) * 0.5)
            path = QPainterPath(self.drag_from)
            path.cubicTo(QPointF(self.drag_from.x() + dx, self.drag_from.y()),
                         QPointF(end.x() - dx, end.y()), end)
            p.setPen(QPen(QColor(C.BRAND), 2.5, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setBrush(QColor(C.BRAND))
            p.setPen(Qt.NoPen)
            p.drawEllipse(end, 5, 5)

        # ✕ on the hovered card (remove mapping / cancel pending)
        if not self.dragging and not self.ext_active and self.hover_card_key:
            card = next((c for c in self.left + self.right
                         if c.key == self.hover_card_key and c.removable and not c.is_slot), None)
            if card is not None:
                cr = self._close_rect(card)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(C.RED_SOFT))
                p.drawEllipse(cr)
                p.setPen(QPen(QColor(C.RED), 1.6))
                c = cr.center()
                p.drawLine(QPointF(c.x() - 3.5, c.y() - 3.5), QPointF(c.x() + 3.5, c.y() + 3.5))
                p.drawLine(QPointF(c.x() + 3.5, c.y() - 3.5), QPointF(c.x() - 3.5, c.y() + 3.5))

        # Remove zone while dragging a card inside the map
        if self.dragging:
            zone = self._remove_zone()
            p.setPen(QPen(QColor(C.RED), 1.6 if self.over_remove else 1.2, Qt.DashLine))
            p.setBrush(QColor(C.RED_SOFT if self.over_remove else "#FFF6F5"))
            p.drawRoundedRect(zone, 12, 12)
            p.setPen(QColor(C.RED))
            p.drawText(zone, Qt.AlignCenter, "🗑  Drop here to remove this mapping")
        p.end()

    def _compatible(self, card: Card) -> Optional[bool]:
        """During a drag: True/False if ``card`` could receive the dragged
        item, None if the card isn't a target at all."""
        if self.dragging:
            if card.side == "left":
                return self.can_drop(self.drag_src, card.slot_for)[0] if card.is_slot else None
            if card.is_slot:
                return False
            return self.can_drop(self.drag_src, card.key)[0]
        if self.ext_active:
            if self.ext_kind == "props":
                if card.side == "right" and not card.is_slot:
                    return self.external_ok(self.ext_kind, self.ext_keys, card)
                if card.side == "left" and card.is_slot:
                    return self.external_ok(self.ext_kind, self.ext_keys, card)
                return None
            if card.side == "left" and not card.is_slot and card.draggable:
                return self.external_ok(self.ext_kind, self.ext_keys, card)
            if card.side == "right" and card.is_slot:
                return self.external_ok(self.ext_kind, self.ext_keys, card)
        return None

    def _port(self, p: QPainter, pt: QPointF):
        p.setPen(QPen(QColor(C.BRAND_ACCENT), 1.5))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(pt, 5, 5)

    def _close_rect(self, card: Card) -> QRectF:
        return QRectF(card.rect.right() - 22, card.rect.top() + 3, 18, 18)

    def _remove_zone(self) -> QRectF:
        vis = QRectF(self.visibleRegion().boundingRect())
        if vis.isEmpty():
            vis = QRectF(self.rect())
        return QRectF(vis.center().x() - 140, vis.bottom() - 60, 280, 44)

    # Hit testing --------------------------------------------------------
    def _card_at(self, pos: QPointF) -> Optional[Card]:
        return next((c for c in self.left + self.right if c.rect.contains(pos)), None)

    def _link_at(self, pos: QPointF) -> Optional[Link]:
        best, best_d = None, 7.0
        for link in self.links:
            if link.path is None:
                continue
            for i in range(41):
                pt = link.path.pointAtPercent(i / 40)
                d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
                if d < best_d:
                    best, best_d = link, d
        return best

    def _reset_drag(self):
        self._press_pos = None
        self._press_card = None
        self._press_link = None
        self.drag_src = ""
        self.drag_from = None
        self.drag_pos = None
        self.dragging = False
        self.drop_target = None

    # Mouse (internal drag, clicks) --------------------------------------
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        pos = event.position()
        self._reset_drag()
        self._press_pos = pos
        card = self._card_at(pos)
        self._press_card = card
        self._press_close = None
        if card is not None and card.removable and not card.is_slot and self._close_rect(card).contains(pos):
            self._press_close = card
            return
        if card is not None and card.side == "left" and card.draggable and not card.is_slot:
            self.drag_src = card.key
            self.drag_from = QPointF(card.rect.right(), card.rect.center().y())
        elif card is not None and card.side == "right" and card.mapped_by:
            src = next((c for c in self.left if c.key == card.mapped_by), None)
            if src is not None:
                self.drag_src = src.key
                self.drag_from = QPointF(src.rect.right(), src.rect.center().y())
        elif card is None:
            self._press_link = self._link_at(pos)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        pos = event.position()
        if self.drag_src and self._press_pos is not None and event.buttons() & Qt.LeftButton:
            if not self.dragging and (pos - self._press_pos).manhattanLength() > 5:
                self.dragging = True
                QToolTip.hideText()
            if self.dragging:
                self.drag_pos = pos
                self.over_remove = self._remove_zone().contains(pos)
                target = None if self.over_remove else self._card_at(pos)
                ok = (target is not None and target.side == "right" and not target.is_slot
                      and self.can_drop(self.drag_src, target.key)[0]) or \
                     (target is not None and target.side == "left" and target.is_slot
                      and self.can_drop(self.drag_src, target.slot_for)[0])
                self.drop_target = target if ok else None
                if target is not None and target.side == "right" and not ok and not target.is_slot:
                    QToolTip.showText(event.globalPosition().toPoint(),
                                      self.can_drop(self.drag_src, target.key)[1], self)
                self.setCursor(Qt.ClosedHandCursor if ok or target is None or self.over_remove
                               else Qt.ForbiddenCursor)
                self.update()
                return
        card = self._card_at(pos)
        link = None if card else self._link_at(pos)
        hover_key = card.key if card is not None else ""
        if link is not self.hover_link or hover_key != self.hover_card_key:
            self.hover_link = link
            self.hover_card_key = hover_key
            self.update()
        tip = card.tooltip if card else (link.tooltip if link else "")
        if tip:
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()
        if card is not None and card.removable and not card.is_slot and self._close_rect(card).contains(pos):
            self.setCursor(Qt.PointingHandCursor)
            QToolTip.showText(event.globalPosition().toPoint(),
                              "Cancel this new link" if card.pending else "Remove this mapping", self)
        elif card is not None and ((card.side == "left" and card.draggable and not card.is_slot) or
                                   (card.side == "right" and card.mapped_by)):
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.PointingHandCursor if (card or link) else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        pos = event.position()
        gpos = event.globalPosition().toPoint()
        if self._press_close is not None:
            card = self._press_close
            self._press_close = None
            if self._close_rect(card).contains(pos):
                self.on_card_remove(card)
            return
        if self.dragging:
            target, src, remove = self.drop_target, self.drag_src, self.over_remove
            self._reset_drag()
            self.over_remove = False
            self.setCursor(Qt.ArrowCursor)
            self.update()
            if remove:
                self.on_remove_key(src)
            elif target is not None:
                self.on_connect(src, target.slot_for if target.is_slot else target.key)
            return
        press_card, press_link = self._press_card, self._press_link
        moved = self._press_pos is not None and (pos - self._press_pos).manhattanLength() > 5
        self._reset_drag()
        if not moved and press_card is not None and press_card.rect.contains(pos):
            close_hit = press_card.is_slot and pos.x() >= press_card.rect.right() - 32
            self.on_card_click(press_card, close_hit)
            return
        if not moved and press_link is not None and self._link_at(pos) is press_link:
            self.on_link_click(press_link, gpos)
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        pos = QPointF(event.pos())
        card = self._card_at(pos)
        if card is not None:
            self.on_card_menu(card, event.globalPos())
            return
        link = self._link_at(pos)
        if link is not None:
            self.on_link_click(link, event.globalPos())

    def leaveEvent(self, event):  # noqa: N802
        if self.hover_link is not None or self.hover_card_key:
            self.hover_link = None
            self.hover_card_key = ""
            self.update()
        super().leaveEvent(event)

    # External drops (from the side lists) -------------------------------
    def dragEnterEvent(self, event):  # noqa: N802
        kind, keys = _keys_from_mime(event.mimeData())
        if not kind or not keys:
            event.ignore()
            return
        self.ext_kind, self.ext_keys, self.ext_active = kind, keys, True
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.update()

    def dragMoveEvent(self, event):  # noqa: N802
        if not self.ext_active:
            event.ignore()
            return
        card = self._card_at(event.position())
        ok = card is not None and self._compatible(card) is True
        self.drop_target = card if ok else None
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.update()

    def dragLeaveEvent(self, event):  # noqa: N802
        self.ext_active = False
        self.drop_target = None
        self.update()

    def dropEvent(self, event):  # noqa: N802
        kind, keys = _keys_from_mime(event.mimeData())
        target = self.drop_target
        self.ext_active = False
        self.drop_target = None
        self.update()
        if kind and keys:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            # Let the drag finish before opening any confirmation dialog.
            QTimer.singleShot(0, lambda: self.on_external_drop(kind, keys, target))


# ── Window ──────────────────────────────────────────────────────────────
class MappingPreviewWindow(QWidget):
    """Separate, non-modal window. ``page`` is the MappingPage; ``parts``
    is a list of {label, part_number, description, cost, props}."""

    def __init__(self, page, parts: List[dict], title: str = ""):
        super().__init__(page, Qt.Window)
        self.page = page
        self.parts = parts or []
        self.pending_props: List[str] = []
        self.pending_fields: List[str] = []
        self.selected: Tuple[str, str] = ("", "")     # ("prop"|"field", key) pending item
        self.history: List[Dict[str, str]] = []
        self._drag_focus: Tuple[str, List[str]] = ("", [])
        self._last_list = ""        # "left" | "right": which list the user selected in last
        self.setWindowTitle(f"Mapping editor{' - ' + title if title else ''}")
        self.resize(1480, 860)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top bar
        bar = QWidget()
        bar.setObjectName("PreviewBar")
        bar.setStyleSheet(f"#PreviewBar {{ background: {C.CARD}; border-bottom: 1px solid {C.LINE}; }}")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(18, 10, 18, 10)
        bl.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("Mapping editor", "h2"))
        titles.addWidget(label("Drag an Inventor property and an Odoo field into the centre - in either order - "
                               "and they link. Ctrl/Shift-click to drag several. To remove: hover a card and click ✕, "
                               "or drag it onto the remove zone.", "small", wrap=True))
        bl.addLayout(titles, 1)
        self.toggle_left = button("Inventor list", on_click=lambda: self._toggle(self.left_panel))
        self.toggle_left.setCheckable(True)
        self.toggle_left.setChecked(True)
        bl.addWidget(self.toggle_left)
        self.toggle_right = button("Odoo list", on_click=lambda: self._toggle(self.right_panel))
        self.toggle_right.setCheckable(True)
        self.toggle_right.setChecked(True)
        bl.addWidget(self.toggle_right)
        bl.addWidget(button("Close", on_click=self.close))
        root.addWidget(bar)

        # Edit / view bar
        ebar = QWidget()
        ebar.setObjectName("EditBar")
        ebar.setStyleSheet(f"#EditBar {{ background: {C.CARD}; border-bottom: 1px solid {C.LINE}; }}")
        el = QHBoxLayout(ebar)
        el.setContentsMargins(18, 7, 18, 7)
        el.setSpacing(10)
        el.addWidget(label("Part:", "muted"))
        self.part_combo = QComboBox()
        self.part_combo.setMinimumWidth(240)
        self.part_combo.addItem("All parts", -1)
        for i, part in enumerate(self.parts):
            self.part_combo.addItem(part["label"], i)
        self.part_combo.currentIndexChanged.connect(self.rebuild)
        el.addWidget(self.part_combo)
        self.show_builtin = QCheckBox("Built-in fields")
        self.show_builtin.setChecked(True)
        self.show_builtin.toggled.connect(self.rebuild)
        el.addWidget(self.show_builtin)
        self.animate = QCheckBox("Animate flow")
        self.animate.setChecked(True)
        self.animate.toggled.connect(self._update_timer)
        el.addWidget(self.animate)
        el.addSpacing(12)
        for text, color, dashed in (("Saved", STATUS_COLORS["saved"], False),
                                    ("Unsaved", STATUS_COLORS["unsaved"], False),
                                    ("Problem", STATUS_COLORS["problem"], False),
                                    ("Always sent", STATUS_COLORS["builtin"], False),
                                    ("Pending", C.AMBER, True)):
            sw = label("┅┅" if dashed else "━━")
            sw.setStyleSheet(f"color: {color}; font-weight: 700;")
            el.addWidget(sw)
            el.addWidget(label(text, "small"))
        el.addStretch(1)
        self.counts = label("", "small")
        el.addWidget(self.counts)
        self.undo_button = button("Undo", icon=make_icon("arrow-left", C.INK_2), on_click=self.undo)
        self.undo_button.setToolTip("Undo the last change (Ctrl+Z)")
        el.addWidget(self.undo_button)
        self.dirty_chip = Chip("Unsaved changes", "warn")
        el.addWidget(self.dirty_chip)
        self.save_button = button("Save mapping", variant="primary", icon=make_icon("save", "#FFFFFF"),
                                  on_click=self.save)
        el.addWidget(self.save_button)
        root.addWidget(ebar)

        # Three panels
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.left_panel = PalettePanel(
            "INVENTOR PROPERTIES",
            "Drag into the centre (Ctrl/Shift for several). Double-click fills the selected pending Odoo field.",
            MIME_PROPS)
        self.left_panel.setMinimumWidth(240)
        self.right_panel = PalettePanel(
            "ODOO FIELDS",
            "Compatible fields are shown first. Drag onto a pending slot, or double-click to link.",
            MIME_FIELDS)
        self.right_panel.setMinimumWidth(260)
        self.canvas = MapCanvas()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.canvas)
        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(scroll)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([300, 860, 320])
        root.addWidget(self.splitter, 1)

        # Wiring
        self.canvas.can_drop = self.can_drop
        self.canvas.on_connect = self.connect_fields
        self.canvas.on_link_click = self.link_menu
        self.canvas.on_card_menu = self.card_menu
        self.canvas.on_card_click = self.card_click
        self.canvas.on_card_remove = self.remove_card
        self.canvas.on_remove_key = self.remove_key
        self.canvas.on_external_drop = self.external_drop
        self.canvas.external_ok = self.external_ok
        # Selecting in one list re-orders/highlights the OTHER list only (never
        # rebuild the list being clicked - that would break Shift/Ctrl-select).
        self.left_panel.selection_changed.connect(lambda _k: self._on_select("left"))
        self.right_panel.selection_changed.connect(lambda _k: self._on_select("right"))
        self.left_panel.activated.connect(self._activate_prop)
        self.right_panel.activated.connect(self._activate_field)
        self.left_panel.list.drag_started.connect(lambda keys: self._set_drag_focus("props", keys))
        self.right_panel.list.drag_started.connect(lambda keys: self._set_drag_focus("fields", keys))
        self.left_panel.list.drag_finished.connect(lambda: self._set_drag_focus("", [], "props"))
        self.right_panel.list.drag_finished.connect(lambda: self._set_drag_focus("", [], "fields"))
        QShortcut(QKeySequence.Undo, self, activated=self.undo)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.cancel_selected)
        # Bound method (not a lambda) so Qt drops the connection when this
        # window is closed and deleted - a lambda kept firing on the deleted
        # buttons ("Internal C++ object ... already deleted").
        page.dirty_changed.connect(self._on_page_dirty)

        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.canvas.tick)
        self.rebuild()

    # Window behaviour -----------------------------------------------------
    def _toggle(self, panel: QWidget):
        panel.setVisible(not panel.isVisible())
        self.toggle_left.setChecked(self.left_panel.isVisible())
        self.toggle_right.setChecked(self.right_panel.isVisible())

    def _update_timer(self):
        if self.animate.isChecked() and self.isVisible():
            self.timer.start()
        else:
            self.timer.stop()
            self.canvas.update()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._update_timer()

    def hideEvent(self, event):  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    # Compatibility --------------------------------------------------------
    def _kind(self, prop: str) -> Optional[str]:
        st = self.page.stats.get(prop)
        if st is None:
            return None
        return "Text" if st.kind == "Unknown" else st.kind

    def _field_ok(self, fname: str) -> Tuple[bool, str]:
        meta = self.page.odoo_fields.get(fname)
        if not meta:
            return False, "This field is not available in the connected Odoo database."
        if is_blocked(fname):
            return False, "This field is managed by Odoo and can't be filled from Inventor."
        return True, ""

    def fits(self, prop: str, fname: str) -> bool:
        ok, _ = self._field_ok(fname)
        if not ok:
            return False
        kind = self._kind(prop)
        return not kind or kind_fits(kind, (self.page.odoo_fields.get(fname) or {}).get("type"))

    def can_drop(self, prop: str, fname: str) -> Tuple[bool, str]:
        if not prop or not fname or fname.startswith(SLOT):
            return False, ""
        ok, why = self._field_ok(fname)
        if not ok:
            return False, why
        if not self.fits(prop, fname):
            meta = self.page.odoo_fields.get(fname) or {}
            st = self.page.stats.get(prop)
            return False, (f"A {st.kind if st else '?'} property can't be stored in a "
                           f"{TYPE_LABELS.get(meta.get('type'), meta.get('type'))} field.")
        if self.page.current_mapping().get(prop) == fname:
            return False, "Already mapped to this field."
        return True, ""

    def external_ok(self, kind: str, keys: List[str], card: Optional[Card]) -> bool:
        if card is None or not keys:
            return False
        if kind == "props":
            if card.side == "right" and not card.is_slot:
                return self.can_drop(keys[0], card.key)[0]
            if card.side == "left" and card.is_slot:         # pending field waiting for a property
                return self.can_drop(keys[0], card.slot_for)[0]
            return False
        if card.side == "left" and not card.is_slot and card.draggable:
            return self.can_drop(card.key, keys[0])[0]
        if card.side == "right" and card.is_slot:            # pending property waiting for a field
            return self.can_drop(card.slot_for, keys[0])[0]
        return False

    # Editing ------------------------------------------------------------
    def _remember(self):
        snap = dict(self.page.current_mapping())
        if not self.history or self.history[-1] != snap:
            self.history.append(snap)
            del self.history[:-50]
        self._update_edit_bar()

    def undo(self):
        current = self.page.current_mapping()
        while self.history and self.history[-1] == current:
            self.history.pop()
        if not self.history:
            return
        self.page.replace_mapping(self.history.pop())
        self._update_edit_bar()

    def _on_page_dirty(self, _dirty: bool):
        try:
            self._update_edit_bar()
        except RuntimeError:      # window already deleted
            pass

    def _update_edit_bar(self):
        self.undo_button.setEnabled(bool(self.history))
        self.dirty_chip.setVisible(self.page.is_dirty())

    def connect_fields(self, prop: str, fname: str) -> bool:
        ok, why = self.can_drop(prop, fname)
        if not ok:
            if why:
                QMessageBox.information(self, "Can't link these", why)
            return False
        mapping = self.page.current_mapping()
        other = next((p for p, f in mapping.items() if f == fname and p != prop), None)
        label_f = (self.page.odoo_fields.get(fname) or {}).get("string") or fname
        if other:
            if QMessageBox.question(
                    self, "Replace mapping?",
                    f"“{label_f}” is already filled from “{english_label(other)}”.\n\n"
                    f"Replace it with “{english_label(prop)}”?") != QMessageBox.Yes:
                return False
        old = mapping.get(prop)
        if old and old != fname:
            old_label = (self.page.odoo_fields.get(old) or {}).get("string") or old
            if QMessageBox.question(
                    self, "Move mapping?",
                    f"“{english_label(prop)}” is mapped to “{old_label}”.\n\n"
                    f"Move it to “{label_f}” instead?") != QMessageBox.Yes:
                return False
        self._remember()
        if prop in self.pending_props:
            self.pending_props.remove(prop)
        if fname in self.pending_fields:
            self.pending_fields.remove(fname)
        if self.selected[1] in (prop, fname):
            self.selected = ("", "")
        self.page.assign(prop, fname)   # -> mapping_changed -> rebuild()
        return True

    def _on_canvas_fields(self) -> set:
        mapping = self.page.current_mapping()
        shown = set(mapping.values())
        if self.show_builtin.isChecked():
            shown |= BUILTIN_FIELDS
        return shown

    def _add_pending(self, kind: str, keys: List[str]):
        """Add properties / fields as unfinished links. Items already on the
        canvas are skipped - link those by dragging onto their card."""
        mapping = self.page.current_mapping()
        target = self.pending_props if kind == "props" else self.pending_fields
        on_canvas = set(mapping) if kind == "props" else self._on_canvas_fields()
        added, skipped = [], []
        for k in keys:
            if k in target:
                continue
            if k in on_canvas or (kind == "fields" and not self._field_ok(k)[0]):
                skipped.append(k)
                continue
            target.append(k)
            added.append(k)
        if added:
            self.selected = ("prop" if kind == "props" else "field", added[0])
        self.rebuild()
        if skipped:
            names = ", ".join((english_label(k) if kind == "props"
                               else (self.page.odoo_fields.get(k) or {}).get("string") or k) for k in skipped[:4])
            self.counts.setText(f"Already in the map (drag onto its card instead): {names}")

    def external_drop(self, kind: str, keys: List[str], target: Optional[Card]):
        """Drop from a side list. On a card -> link to it. On empty space ->
        first fill the waiting items of the other kind (e.g. a pending Odoo
        field waits for a property), the rest become pending."""
        if not keys:
            return
        rest = list(keys)
        if target is not None and self.external_ok(kind, keys, target):
            first = rest.pop(0)
            if kind == "props":
                fname = target.slot_for if target.is_slot else target.key
                self.connect_fields(first, fname)
            else:
                prop = target.slot_for if target.is_slot else target.key
                self.connect_fields(prop, first)
        elif target is not None and not target.is_slot and target.key and not target.key.startswith("__"):
            # Dropped on a card that can't take it: say why instead of silently adding.
            prop, fname = (keys[0], target.key) if kind == "props" else (target.key, keys[0])
            if (kind == "props" and target.side == "right") or (kind == "fields" and target.side == "left"):
                ok, why = self.can_drop(prop, fname)
                if not ok and why:
                    QMessageBox.information(self, "Can't link these", why)
                    return
            rest = self._fill_waiting(kind, rest)
        else:
            rest = self._fill_waiting(kind, rest)
        if rest:
            self._add_pending(kind, rest)
        else:
            self.rebuild()

    def _fill_waiting(self, kind: str, keys: List[str]) -> List[str]:
        """Pair dropped items with pending items of the other kind, selected
        one first, in order. Returns the keys that were not used."""
        waiting = list(self.pending_fields if kind == "props" else self.pending_props)
        sel_kind, sel_key = self.selected
        if sel_key in waiting:
            waiting.remove(sel_key)
            waiting.insert(0, sel_key)
        left_over = []
        for key in keys:
            match = None
            for other in waiting:
                prop, fname = (key, other) if kind == "props" else (other, key)
                if self.can_drop(prop, fname)[0]:
                    match = other
                    break
            if match is None:
                left_over.append(key)
                continue
            waiting.remove(match)
            prop, fname = (key, match) if kind == "props" else (match, key)
            if not self.connect_fields(prop, fname):
                left_over.append(key)
        if keys and len(left_over) == len(keys) and waiting:
            # Nothing fitted the waiting item(s) - tell the user instead of
            # quietly adding more pending cards.
            other = waiting[0]
            prop, fname = (keys[0], other) if kind == "props" else (other, keys[0])
            _ok, why = self.can_drop(prop, fname)
            if why:
                QMessageBox.information(self, "Can't link these", why)
                return []
        return left_over

    def _activate_field(self, fname: str):
        """Double-click an Odoo field: fill the selected (or first) pending property."""
        kind, key = self.selected
        prop = key if kind == "prop" else (self.pending_props[0] if self.pending_props else "")
        if prop:
            self.connect_fields(prop, fname)
        else:
            self._add_pending("fields", [fname])

    def _activate_prop(self, prop: str):
        kind, key = self.selected
        fname = key if kind == "field" else (self.pending_fields[0] if self.pending_fields else "")
        if fname:
            self.connect_fields(prop, fname)
        else:
            self._add_pending("props", [prop])

    def remove_card(self, card: Card):
        """✕ on a card or drop on the remove zone."""
        key = card.slot_for if card.is_slot else card.key
        if key in self.pending_props or key in self.pending_fields:
            self._cancel(key)
            return
        mapping = self.page.current_mapping()
        if card.side == "left" and key in mapping:
            self._remove(key)
        elif card.side == "right" and card.mapped_by:
            self._remove(card.mapped_by)

    def remove_key(self, prop: str):
        if prop in self.pending_props:
            self._cancel(prop)
        elif prop in self.page.current_mapping():
            self._remove(prop)

    def card_click(self, card: Card, close_hit: bool):
        if card.is_slot:
            other = card.slot_for
            if close_hit:
                self._cancel(other)
                return
            self.selected = ("prop" if other in self.pending_props else "field", other)
        elif card.pending:
            self.selected = ("prop" if card.side == "left" else "field", card.key)
        else:
            self.selected = ("", "")
        self.rebuild()

    def _cancel(self, key: str):
        if key in self.pending_props:
            self.pending_props.remove(key)
        if key in self.pending_fields:
            self.pending_fields.remove(key)
        if self.selected[1] == key:
            self.selected = ("", "")
        self.rebuild()

    def cancel_selected(self):
        if self.selected[1]:
            self._cancel(self.selected[1])
        elif self.pending_props or self.pending_fields:
            self.pending_props.clear()
            self.pending_fields.clear()
            self.rebuild()

    def _edit_popover(self, gpos: QPoint, prop: str = "", fname: str = "", start_prop: str = ""):
        self._remember()
        self.page.open_popover_at(gpos, prop, fname, start_prop)

    def _remove(self, prop: str):
        self._remember()
        self.page.unassign(prop)

    def link_menu(self, link: Link, gpos: QPoint):
        menu = QMenu(self)
        if link.status == "pending":
            other = link.src if not link.src.startswith(SLOT) else link.dst
            menu.addAction("Cancel this new link", lambda: self._cancel(other))
        elif link.status == "builtin":
            menu.addAction("Always sent by the connector").setEnabled(False)
            menu.addAction("Drop a property on the Odoo card to replace it").setEnabled(False)
        else:
            menu.addAction("Change Odoo field…", lambda: self._edit_popover(gpos, link.src, link.dst))
            menu.addAction("Remove mapping", lambda: self._remove(link.src))
        if link.tooltip:
            menu.addSeparator()
            menu.addAction("Show details", lambda: QToolTip.showText(gpos, link.tooltip, self.canvas))
        menu.exec(gpos)

    def card_menu(self, card: Card, gpos: QPoint):
        mapping = self.page.current_mapping()
        menu = QMenu(self)
        if card.is_slot or card.pending:
            key = card.slot_for if card.is_slot else card.key
            menu.addAction("Cancel this new link", lambda: self._cancel(key))
        elif card.side == "left":
            if card.key.startswith("__"):
                menu.addAction("Always sent by the connector").setEnabled(False)
            elif card.key in mapping:
                menu.addAction("Change Odoo field…", lambda: self._edit_popover(gpos, card.key, mapping[card.key]))
                menu.addAction("Remove mapping", lambda: self._remove(card.key))
        else:
            if card.mapped_by:
                menu.addAction(f"Remove mapping from “{english_label(card.mapped_by)}”",
                               lambda: self._remove(card.mapped_by))
            elif card.locked:
                menu.addAction("Always sent by the connector").setEnabled(False)
        if menu.actions():
            menu.exec(gpos)

    def save(self):
        if self.pending_props or self.pending_fields:
            n = len(self.pending_props) + len(self.pending_fields)
            if QMessageBox.question(
                    self, "Unfinished links",
                    f"{n} new link{'s are' if n != 1 else ' is'} not finished and won't be saved.\n\n"
                    "Save the finished mappings anyway?") != QMessageBox.Yes:
                return
        if self.page.save():
            self.history.clear()
            self._update_edit_bar()
            self.counts.setText("Mapping saved ✓  ·  " + self.counts.text())
            return
        errors = [str(i) for i in getattr(self.page, "_issues", []) if i.level == "error"]
        QMessageBox.warning(
            self, "Mapping not saved",
            ("Fix these problems first (red lines):\n\n" + "\n".join(f"• {e}" for e in errors[:8]))
            if errors else "The mapping could not be saved. See the Field mapping page for details.")

    # Side lists -----------------------------------------------------------
    def _set_drag_focus(self, kind: str, keys: List[str], ended: str = ""):
        self._drag_focus = (kind, keys)
        # Only refresh the list on the other side of the drag.
        if kind == "props" or ended == "props":
            self._refresh_right()
        elif kind == "fields" or ended == "fields":
            self._refresh_left()

    def _on_select(self, side: str):
        self._last_list = side
        if side == "left":
            self._refresh_right()
        else:
            self._refresh_left()

    def _props_focus(self) -> List[str]:
        """Properties the Odoo list should highlight compatible fields for."""
        if self._drag_focus[0] == "props":
            return self._drag_focus[1]
        if self.selected[0] == "prop":
            return [self.selected[1]]
        if self._last_list == "left":
            return self.left_panel.list.selected_keys()
        return []

    def _fields_focus(self) -> List[str]:
        """Odoo fields the Inventor list should highlight properties for."""
        if self._drag_focus[0] == "fields":
            return self._drag_focus[1]
        if self.selected[0] == "field":
            return [self.selected[1]]
        if self._last_list == "right":
            return self.right_panel.list.selected_keys()
        return []

    def _refresh_lists(self):
        self._refresh_left()
        self._refresh_right()

    def _refresh_left(self):
        page = self.page
        mapping = page.current_mapping()
        n_parts = max(len(self.parts), 1)
        props_focus_fields = self._fields_focus()
        fits_l, other_l, with_vals, empty = [], [], [], []
        for name, st in sorted(page.stats.items(), key=lambda kv: english_label(kv[0]).lower()):
            parts = f"{st.count}/{n_parts} parts"
            sample = f" · e.g. {_short(display_value(st.values[0]), 22)}" if st.values else ""
            sub = f"{st.kind} · {parts}{sample}"
            if name in mapping:
                f_label = (page.odoo_fields.get(mapping[name]) or {}).get("string") or mapping[name]
                sub = f"✓ → {f_label}  ·  {st.kind} · {parts}"
            elif name in self.pending_props:
                sub = f"• pending  ·  {sub}"
            e = {"key": name, "title": english_label(name), "subtitle": sub,
                 "tooltip": f"Inventor property: {name}" +
                            (f"\nValues: {', '.join(_short(v, 24) for v in st.values[:6])}" if st.values else "")}
            if props_focus_fields:
                if all(self.fits(name, f) for f in props_focus_fields):
                    e["strong"] = True
                    fits_l.append(e)
                else:
                    e["dim"] = True
                    e["subtitle"] = "not compatible  ·  " + e["subtitle"]
                    other_l.append(e)
            else:
                (with_vals if st.count else empty).append(e)
        if props_focus_fields:
            flabel = ", ".join((page.odoo_fields.get(f) or {}).get("string") or f for f in props_focus_fields[:2])
            left_entries = [{"header": f"Can fill {flabel} ({len(fits_l)})", "color": C.BRAND}] + fits_l
            if other_l:
                left_entries += [{"header": f"Other types ({len(other_l)})"}] + other_l
        else:
            left_entries = []
            if with_vals:
                left_entries += [{"header": f"Has values ({len(with_vals)})"}] + with_vals
            if empty:
                left_entries += [{"header": f"No values in this assembly ({len(empty)})"}] + empty
        self.left_panel.set_entries(left_entries)
        self.left_panel.footer.setText(f"{len(mapping)} of {len(page.stats)} properties mapped")

    def _refresh_right(self):
        page = self.page
        mapping = page.current_mapping()
        used_by = {f: p for p, f in mapping.items()}
        fields_focus_props = self._props_focus()
        fits_r, other_r = [], []
        grouped: Dict[str, List[dict]] = {}
        for fname, meta in sorted(page.odoo_fields.items(), key=lambda kv: (kv[1].get("string") or kv[0]).lower()):
            ftype = meta.get("type")
            sub = f"{TYPE_LABELS.get(ftype, ftype or '')} · {fname}"
            if fname in used_by:
                sub = f"✓ ← {english_label(used_by[fname])}  ·  {sub}"
            elif fname in BUILTIN_FIELDS:
                sub = f"🔒 always sent  ·  {sub}"
            elif fname in self.pending_fields:
                sub = f"• pending  ·  {sub}"
            e = {"key": fname, "title": meta.get("string") or fname, "subtitle": sub,
                 "tooltip": f"Odoo field: {fname}\nType: {TYPE_LABELS.get(ftype, ftype)} ({ftype})"
                            + (f"\n\n{meta.get('help')}" if meta.get("help") else "")}
            if fields_focus_props:
                if all(self.fits(p, fname) for p in fields_focus_props):
                    e["strong"] = True
                    fits_r.append(e)
                else:
                    e["dim"] = True
                    e["subtitle"] = "not compatible  ·  " + e["subtitle"]
                    other_r.append(e)
            else:
                grouped.setdefault(_field_group(fname), []).append(e)
        if fields_focus_props:
            kinds = sorted({self._kind(p) or "?" for p in fields_focus_props})
            what = f"{' / '.join(kinds)} values"
            right_entries = [{"header": f"Can store {what} ({len(fits_r)})", "color": C.BRAND}] + fits_r
            if other_r:
                right_entries += [{"header": f"Other types - not compatible ({len(other_r)})"}] + other_r
        else:
            right_entries = []
            for gname in [g for g, _m in FIELD_GROUPS] + ["Other fields"]:
                items = grouped.get(gname) or []
                if items:
                    head = (f"Vendors › vendor line on the product ({len(items)})" if gname == "Vendors"
                            else f"{gname} ({len(items)})")
                    right_entries += [{"header": head}] + items
        self.right_panel.set_entries(right_entries)
        self.right_panel.footer.setText(
            f"{len(page.odoo_fields)} Odoo product fields" if page.odoo_fields
            else "Odoo fields not loaded - use Refresh Odoo fields on the mapping page")

    # Centre model ---------------------------------------------------------
    def _part(self) -> Optional[dict]:
        idx = self.part_combo.currentData()
        return self.parts[idx] if isinstance(idx, int) and 0 <= idx < len(self.parts) else None

    def _convert(self, value: str, fname: str) -> tuple:
        meta = self.page.odoo_fields.get(fname) or {}
        try:
            v = convert_value(value, meta.get("type"), meta.get("selection"))
        except ConversionError as exc:
            return False, str(exc)
        if v is True:
            return True, "Yes"
        if v is False:
            return True, "No"
        if v is None:
            return True, ""
        return True, display_value(str(v))

    def _prop_card(self, prop: str, group: str, part: Optional[dict], n_parts: int,
                   pending: bool = False) -> Tuple[Card, str]:
        st = self.page.stats.get(prop)
        kind = st.kind if st else "Not in assembly"
        value = ""
        if part is not None:
            value = str((part.get("props") or {}).get(prop) or "").strip()
            sub = f"Value: {_short(display_value(value), 36)}" if value else "Not on this part"
        else:
            sub = (f"{st.count}/{n_parts} parts" + (f" · e.g. {_short(display_value(st.values[0]), 22)}"
                                                     if st.values else "")) if st else "Not in this assembly"
        card = Card("left", prop, english_label(prop), sub, badge=kind.upper(), group=group,
                    muted=part is not None and not value, draggable=True, pending=pending,
                    tooltip=f"Inventor property: <b>{prop}</b><br>Type: {kind}"
                            + (f"<br>Values: {', '.join(_short(v, 24) for v in st.values[:6])}"
                               if st and st.values else "")
                            + "<br><i>Drag onto an Odoo card to link it.</i>")
        return card, value

    def _field_card(self, fname: str, group: str, pending: bool = False) -> Card:
        meta = self.page.odoo_fields.get(fname) or {}
        ftype = meta.get("type") or ""
        badge = TYPE_LABELS.get(ftype, ftype or "?").upper()
        return Card("right", fname, meta.get("string") or fname, fname,
                    badge=badge, group=group,
                    locked=fname in BUILTIN_FIELDS, pending=pending,
                    tooltip=(f"<b>{meta.get('string') or fname}</b> ({fname})<br>"
                             f"Type: {TYPE_LABELS.get(ftype, ftype)} ({ftype})"
                             + (f"<br><span style='color:{C.MUTED}'>{meta.get('help')}</span>"
                                if meta.get("help") else "")))

    def rebuild(self):
        page = self.page
        part = self._part()
        mapping: Dict[str, str] = page.current_mapping()
        saved = page.saved_mapping
        n_parts = max(len(self.parts), 1)
        issues = getattr(page, "_row_issues", {})

        # Drop pending items that got mapped elsewhere.
        self.pending_props = [p for p in self.pending_props if p not in mapping]
        self.pending_fields = [f for f in self.pending_fields if f not in mapping.values()]
        if self.selected[1] and self.selected[1] not in self.pending_props + self.pending_fields:
            self.selected = ("", "")

        left: List[Card] = []
        right: List[Card] = []
        links: List[Link] = []

        # 1) Pending (aligned pairs on both sides)
        for prop in self.pending_props:
            card, _v = self._prop_card(prop, PENDING_GROUP, part, n_parts, pending=True)
            card.removable = True
            left.append(card)
            slot = Card("right", SLOT + prop, "Drop Odoo field here", "", group=PENDING_GROUP,
                        tooltip="Drag a highlighted Odoo field here, or double-click it in the list.")
            right.append(slot)
            links.append(Link(prop, slot.key, "pending", flowing=False,
                              tooltip=f"New link for <b>{english_label(prop)}</b> - choose an Odoo field"))
        for fname in self.pending_fields:
            slot = Card("left", SLOT + fname, "Drop property here", "", group=PENDING_GROUP,
                        tooltip="Drag an Inventor property here, or double-click it in the list.")
            left.append(slot)
            fcard = self._field_card(fname, PENDING_GROUP, pending=True)
            fcard.removable = True
            right.append(fcard)
            links.append(Link(slot.key, fname, "pending", flowing=False,
                              tooltip="New link - choose an Inventor property"))

        # 2) Built-in writes
        right_cards: Dict[str, Card] = {}
        mapped_targets = set(mapping.values())
        if self.show_builtin.isChecked():
            for key, title, sub, fname in BUILTIN:
                if fname in mapped_targets:
                    continue
                value = ""
                if part is not None:
                    value = {"__description": part.get("description") or part.get("part_number"),
                             "__part_number": part.get("part_number"),
                             "__cost": part.get("cost")}[key] or ""
                left.append(Card("left", key, title,
                                 (f"Value: {_short(display_value(value), 36)}" if part is not None and value
                                  else "No value on this part" if part is not None else sub),
                                 group="Built-in part data", muted=part is not None and not value,
                                 tooltip=f"Always sent by the connector → {fname}"))
                rc = right_cards.get(fname) or self._field_card(fname, _field_group(fname))
                right_cards[fname] = rc
                if part is not None and value:
                    ok, shown = self._convert(value, fname)
                    rc.sub = f"{fname}  →  {_short(shown, 26)}" if ok else f"{fname}  →  ✗ {shown}"
                links.append(Link(key, fname, "builtin", dashed=part is not None and not value,
                                  tooltip=f"<b>{title}</b> → <b>{rc.title}</b><br>Always sent by the connector"))

        # 3) Mapped properties
        for prop, fname in sorted(mapping.items(), key=lambda kv: english_label(kv[0]).lower()):
            card, value = self._prop_card(prop, "Mapped properties", part, n_parts)
            left.append(card)
            rc = right_cards.get(fname) or self._field_card(fname, _field_group(fname))
            right_cards[fname] = rc
            rc.mapped_by = prop
            rc.removable = True
            card.removable = True
            if any(i.level == "error" for i in issues.get(prop, [])):
                status = "problem"
            elif saved.get(prop) == fname:
                status = "saved"
            else:
                status = "unsaved"
            dashed = part is not None and not value
            if part is not None and value:
                ok, shown = self._convert(value, fname)
                rc.sub = f"{fname}  →  {_short(shown, 26)}" if ok else f"{fname}  →  ✗ {shown}"
                if not ok:
                    status = "problem"
            elif part is not None:
                rc.sub = f"{fname}  →  (unchanged)"
            details, _ok = page.details_html(prop, fname, candidate_old=prop)
            links.append(Link(prop, fname, status, dashed=dashed, tooltip=details))

        order = {name: i for i, (name, _m) in enumerate(FIELD_GROUPS)}
        right += sorted(right_cards.values(), key=lambda c: (order.get(c.group, 99), c.title.lower()))
        left_order = {PENDING_GROUP: 0, "Built-in part data": 1, "Mapped properties": 2}
        left.sort(key=lambda c: left_order.get(c.group, 9))
        self.canvas.selected_key = self.selected[1]
        self.canvas.set_model(left, right, links)

        self._refresh_lists()
        self._update_edit_bar()
        flowing = sum(1 for l in links if not l.dashed and l.status != "pending")
        pending = len(self.pending_props) + len(self.pending_fields)
        self.counts.setText(f"{len(mapping)} mapped · {flowing} active"
                            + (f" · {pending} pending" if pending else "")
                            + (f" · {part['label']}" if part else ""))

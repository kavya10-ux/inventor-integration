"""Step 3 - "Map fields": CAD custom property -> Odoo product field.

Layout:
* The page is a simple list:  Inventor property → Odoo field   example   ✎ ✕
* Hovering a row shows a details card (types on both sides, values, what
  will be written, problems).
* "+ Add mapping" / ✎ open a small popover anchored to the button (not a
  blocking dialog) with 3 steps: 1 property → 2 Odoo field → 3 confirm.
  It closes on Esc or a click outside.
"""
from __future__ import annotations

import html
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .mapping_rules import (
    RELATIONAL,
    TYPE_LABELS,
    ConversionError,
    MappingIssue,
    convert_value,
    has_errors,
    QTY_PATH,
    UOM_PATH,
    is_blocked,
    kind_fits,
    load_units,
    unit_applies,
    validate_mapping,
)
from .property_labels import display_value, english_label
from .review_model import PropStats
from .theme import C
from .ui_widgets import Banner, Chip, button, card, label, make_icon

KIND_CHIP = {"Text": "muted", "Number": "update", "Yes/No": "assembly", "Date": "ok", "Unknown": "warn"}

# What ensure_product() always writes by default, unless a mapping targets
# the same field. Internal reference is also the key used to find (update)
# an existing product instead of creating a duplicate.
DEFAULT_WRITES = [
    ("name", "Product name", "Description (or Part No)"),
    ("default_code", "Internal reference", "Part No (or file name)"),
]

COL_PROP_W = 0   # stretch
COL_EXAMPLE_W = 170
COL_STATUS_W = 110
COL_UNIT_W = 130


class UnitCombo(QComboBox):
    """Unit dropdown in a mapping row; ignores the mouse wheel unless it
    has focus so scrolling the list doesn't change units by accident."""

    def wheelEvent(self, event):  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


def _short(text, n: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _esc(text) -> str:
    return html.escape(str(text or ""))


def _type_name(ftype: Optional[str]) -> str:
    return TYPE_LABELS.get(ftype or "", ftype or "?")


# ── Search + list widget (used inside the popover) ───────────────────────
class SearchList(QWidget):
    """Search box + list. Entries: {key, title, subtitle, enabled, tooltip}
    or {header: "Section"}. Emits ``picked(key)``."""

    picked = Signal(object)

    def __init__(self, placeholder: str, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText(placeholder)
        self.search.addAction(make_icon("search", C.MUTED), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        lay.addWidget(self.search)
        self.list = QListWidget()
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setStyleSheet(
            f"QListWidget {{ border: 1px solid {C.LINE}; border-radius: 6px; background: {C.CARD}; outline: none; }}"
            f"QListWidget::item {{ padding: 6px 8px; border-radius: 4px; }}"
            f"QListWidget::item:hover {{ background: {C.BRAND_SOFT}; }}"
            f"QListWidget::item:selected {{ background: {C.BRAND_SOFT}; color: {C.INK}; }}"
        )
        self.list.itemClicked.connect(self._on_item)
        self.list.itemActivated.connect(self._on_item)
        lay.addWidget(self.list, 1)
        self.empty = label("No matches", "small")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.hide()
        lay.addWidget(self.empty)
        self._entries: List[dict] = []

    def set_items(self, entries: List[dict], selected: str = ""):
        self._entries = entries
        self.list.clear()
        hf = QFont(self.font())
        hf.setBold(True)
        hf.setPointSizeF(max(7.5, hf.pointSizeF() - 1))
        for i, e in enumerate(entries):
            if e.get("header"):
                it = QListWidgetItem(e["header"].upper())
                it.setFlags(Qt.NoItemFlags)
                it.setFont(hf)
                it.setForeground(Qt.gray)
            else:
                it = QListWidgetItem(e["title"] + (f"\n{e['subtitle']}" if e.get("subtitle") else ""))
                if not e.get("enabled", True):
                    it.setFlags(Qt.NoItemFlags)
                if e.get("tooltip"):
                    it.setToolTip(e["tooltip"])
            it.setData(Qt.UserRole, i)
            self.list.addItem(it)
            if selected and e.get("key") == selected:
                it.setSelected(True)
                self.list.setCurrentItem(it)
        self.search.clear()
        self._filter("")
        if self.list.currentItem() is not None:
            self.list.scrollToItem(self.list.currentItem())

    def _filter(self, text: str):
        q = (text or "").strip().lower()
        header_row, header_has, any_visible = None, False, False
        for row in range(self.list.count()):
            e = self._entries[self.list.item(row).data(Qt.UserRole)]
            if e.get("header"):
                if header_row is not None:
                    self.list.item(header_row).setHidden(not header_has)
                header_row, header_has = row, False
                continue
            hay = f"{e.get('title', '')} {e.get('subtitle', '')} {e.get('key', '')}".lower()
            show = not q or q in hay
            self.list.item(row).setHidden(not show)
            header_has = header_has or show
            any_visible = any_visible or show
        if header_row is not None:
            self.list.item(header_row).setHidden(not header_has)
        self.empty.setVisible(not any_visible)

    def _first_pickable(self) -> Optional[QListWidgetItem]:
        for row in range(self.list.count()):
            it = self.list.item(row)
            if not it.isHidden() and it.flags() & Qt.ItemIsEnabled:
                return it
        return None

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.search and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                it = self.list.currentItem()
                if it is None or it.isHidden() or not (it.flags() & Qt.ItemIsEnabled):
                    it = self._first_pickable()
                if it is not None:
                    self._on_item(it)
                return True
            if event.key() == Qt.Key_Down:
                it = self._first_pickable()
                if it is not None:
                    self.list.setFocus()
                    self.list.setCurrentItem(it)
                return True
        return super().eventFilter(obj, event)

    def _on_item(self, item: QListWidgetItem):
        if not item or not (item.flags() & Qt.ItemIsEnabled):
            return
        e = self._entries[item.data(Qt.UserRole)]
        if not e.get("header"):
            self.picked.emit(e["key"])


# ── Popover: 1 property → 2 Odoo field → 3 confirm ───────────────────────
class MappingPopover(QFrame):
    """Small panel anchored to a button. Qt.Popup -> closes on Esc or a
    click outside, and doesn't block the rest of the window."""

    done = Signal(str, str, str)   # old_prop ("" when adding), prop, field

    STEP_PROP, STEP_FIELD, STEP_CONFIRM = range(3)

    def __init__(self, page: "MappingPage", old_prop: str = "", old_field: str = "",
                 start_prop: str = ""):
        super().__init__(page, Qt.Popup)
        self.page = page
        self.old_prop = old_prop
        self.prop = old_prop or start_prop
        self.field = old_field
        self.field_parent = old_field.split(".", 1)[0] if "." in (old_field or "") else ""
        self.setObjectName("MapPopover")
        self.setStyleSheet(
            f"#MapPopover {{ background: {C.CARD}; border: 1px solid {C.LINE}; border-radius: 10px; }}")
        self.setFixedSize(500, 470)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.title = label("Edit mapping" if old_prop else "Add mapping", "h3")
        top.addWidget(self.title)
        top.addStretch(1)
        close = button("", variant="ghost", icon=make_icon("close", C.MUTED), on_click=self.close)
        close.setToolTip("Close (Esc)")
        top.addWidget(close)
        lay.addLayout(top)

        steps = QHBoxLayout()
        steps.setSpacing(6)
        self.step_labels = []
        for i, name in enumerate(["1  Property", "2  Odoo field", "3  Confirm"]):
            lbl = label(name, "small")
            self.step_labels.append(lbl)
            steps.addWidget(lbl)
            if i < 2:
                sep = label("›", "small")
                steps.addWidget(sep)
        steps.addStretch(1)
        lay.addLayout(steps)

        self.context = label("", "small", wrap=True)
        lay.addWidget(self.context)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        self.prop_list = SearchList("Search Inventor property or value…")
        self.prop_list.picked.connect(self._on_prop)
        self.stack.addWidget(self.prop_list)

        self.field_list = SearchList("Search Odoo field…")
        self.field_list.picked.connect(self._on_field)
        self.stack.addWidget(self.field_list)

        confirm = QWidget()
        cl = QVBoxLayout(confirm)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(8)
        self.confirm_box = label("", wrap=True)
        self.confirm_box.setTextFormat(Qt.RichText)
        self.confirm_box.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.confirm_box.setStyleSheet(
            f"background: {C.BG}; border: 1px solid {C.LINE}; border-radius: 8px; padding: 10px;")
        cl.addWidget(self.confirm_box, 1)
        self.stack.addWidget(confirm)

        bottom = QHBoxLayout()
        self.back_button = button("Back", icon=make_icon("arrow-left", C.INK_2), on_click=self._back)
        bottom.addWidget(self.back_button)
        bottom.addStretch(1)
        self.ok_button = button("Add mapping", variant="primary", icon=make_icon("check", "#FFFFFF"),
                                on_click=self._finish)
        bottom.addWidget(self.ok_button)
        lay.addLayout(bottom)

        # Editing starts at the Odoo field (the usual thing to change).
        self._go(self.STEP_FIELD if self.prop else self.STEP_PROP)

    # Navigation
    def _go(self, step: int):
        self.stack.setCurrentIndex(step)
        for i, lbl in enumerate(self.step_labels):
            lbl.setStyleSheet(
                f"color: {C.BRAND if i == step else C.INK if i < step else C.MUTED};"
                f" font-weight: {700 if i == step else 500}; font-size: 9pt;")
        self.back_button.setVisible(step > self.STEP_PROP)
        self.ok_button.setVisible(step == self.STEP_CONFIRM)
        if step == self.STEP_PROP:
            self.context.setText("Which Inventor property should go to Odoo?")
            self.prop_list.set_items(self.page.property_items(self.old_prop), self.prop)
            QTimer.singleShot(0, self.prop_list.search.setFocus)
        elif step == self.STEP_FIELD:
            st = self.page.stats.get(self.prop)
            kind = st.kind if st else "not in this assembly"
            self.context.setText(f"Write “{english_label(self.prop)}” ({kind}) into which Odoo field? "
                                 "Fields that can't store this type are greyed out.")
            if self.field_parent:
                label_p = next((m.get("parent_string") for m in self.page.odoo_fields.values()
                                if m.get("parent") == self.field_parent), self.field_parent)
                self.context.setText(f"Product › {label_p}:  which {label_p.lower()} field "
                                     f"should “{english_label(self.prop)}” ({kind}) fill?")
            self.field_list.set_items(
                self.page.field_items(self.prop, self.old_prop, self.field_parent), self.field)
            QTimer.singleShot(0, self.field_list.search.setFocus)
        else:
            self.context.setText("Check what will be written, then confirm.")
            html_text, ok = self.page.details_html(self.prop, self.field, candidate_old=self.old_prop)
            self.confirm_box.setText(html_text)
            self.ok_button.setText("Save change" if self.old_prop else "Add mapping")
            self.ok_button.setEnabled(ok)
            self.ok_button.setToolTip("" if ok else "Fix the problem first (choose another field).")

    def _back(self):
        self._go(max(self.STEP_PROP, self.stack.currentIndex() - 1))

    def _on_prop(self, key):
        if key != self.prop:
            self.field = ""
            self.field_parent = ""
        self.prop = key
        self._go(self.STEP_FIELD)

    def _on_field(self, key):
        if key == "__back__":
            self.field_parent = ""
            self._go(self.STEP_FIELD)
            return
        if key.startswith("__open__:"):
            self.field_parent = key.split(":", 1)[1]
            self._go(self.STEP_FIELD)
            return
        if key.startswith("__"):
            return
        self.field = key
        self._go(self.STEP_CONFIRM)

    def _finish(self):
        if self.prop and self.field:
            self.done.emit(self.old_prop, self.prop, self.field)
        self.close()

    def show_at_global(self, pos: QPoint):
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = min(max(geo.left(), pos.x()), geo.right() - self.width())
        y = min(max(geo.top(), pos.y()), geo.bottom() - self.height())
        self.move(QPoint(x, y))
        self.show()

    def show_at(self, anchor: QWidget):
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 4))
        screen = anchor.screen().availableGeometry() if anchor.screen() else None
        if screen is not None:
            if pos.y() + self.height() > screen.bottom():
                pos.setY(max(screen.top(), anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 4))
            if pos.x() + self.width() > screen.right():
                pos.setX(max(screen.left(), screen.right() - self.width()))
        self.move(pos)
        self.show()


# ── One line in the list ────────────────────────────────────────────────
class MappingListRow(QFrame):
    edit_requested = Signal(str, object)    # prop, anchor widget
    delete_requested = Signal(str)
    menu_requested = Signal(str, object)    # prop, global QPoint
    unit_changed = Signal(str, object)      # prop, {"id","name"} or None

    def __init__(self, prop: str, parent=None):
        super().__init__(parent)
        self.prop = prop
        self.setObjectName("MapListRow")
        self.setAttribute(Qt.WA_Hover, True)
        self.setStyleSheet(
            f"#MapListRow {{ border-bottom: 1px solid {C.LINE_SOFT}; background: transparent; }}"
            f"#MapListRow:hover {{ background: {C.BRAND_SOFT}; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 9, 8, 9)
        lay.setSpacing(10)
        self.prop_label = label("")
        self.prop_label.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.prop_label, 1)
        arrow = label("→")
        arrow.setStyleSheet(f"color: {C.MUTED};")
        lay.addWidget(arrow)
        self.field_label = label("")
        lay.addWidget(self.field_label, 1)
        self.unit_combo = UnitCombo()
        self.unit_combo.setFocusPolicy(Qt.StrongFocus)
        self.unit_combo.setFixedWidth(COL_UNIT_W)
        self.unit_combo.setMaxVisibleItems(20)
        self.unit_combo.currentIndexChanged.connect(
            lambda _i: self.unit_changed.emit(self.prop, self.unit_combo.currentData()))
        lay.addWidget(self.unit_combo)
        self.example = label("", "small")
        self.example.setFixedWidth(COL_EXAMPLE_W)
        lay.addWidget(self.example)
        self.status = Chip("", "muted")
        self.status.setFixedWidth(COL_STATUS_W)
        self.status.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.status)
        self.edit_button = button("", variant="ghost", icon=make_icon("list", C.INK_2),
                                  on_click=lambda: self.edit_requested.emit(self.prop, self.edit_button))
        self.edit_button.setToolTip("Edit mapping")
        lay.addWidget(self.edit_button)
        self.delete_button = button("", variant="ghost", icon=make_icon("close", C.MUTED),
                                    on_click=lambda: self.delete_requested.emit(self.prop))
        self.delete_button.setToolTip("Remove mapping")
        lay.addWidget(self.delete_button)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        self.edit_requested.emit(self.prop, self.edit_button)
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        self.menu_requested.emit(self.prop, event.globalPos())


# ── Page ────────────────────────────────────────────────────────────────
class MappingPage(QWidget):
    dirty_changed = Signal(bool)
    saved = Signal()
    mapping_changed = Signal()

    def __init__(self, stats: Dict[str, PropStats], saved_mapping: Dict[str, str],
                 odoo_fields: Dict[str, dict], fields_error: Optional[str],
                 mapping_service, parent=None,
                 fields_loader: Optional[Callable[[], Dict[str, dict]]] = None,
                 parts: Optional[List[dict]] = None, title: str = "",
                 uoms: Optional[List[dict]] = None,
                 uoms_loader: Optional[Callable[[], List[dict]]] = None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.stats = stats
        self.saved_mapping = {k: v for k, v in dict(saved_mapping).items() if v}
        self.mapping: Dict[str, str] = dict(self.saved_mapping)   # working copy
        self.odoo_fields = odoo_fields or {}
        self.mapping_service = mapping_service
        self.fields_loader = fields_loader
        self._fields_error = fields_error
        self._issues: List[MappingIssue] = []
        self._row_issues: Dict[str, List[MappingIssue]] = {}
        self._rows: Dict[str, MappingListRow] = {}
        self._dirty = False
        self._popover: Optional[MappingPopover] = None
        self.parts = parts or []
        self.title = title
        self.uoms: List[dict] = list(uoms or [])
        self.uoms_loader = uoms_loader
        self._preview = None
        self._options = self._load_options()
        # Unit per mapping row: {property: {"id", "name"}} (saved in the options file)
        self.saved_units: Dict[str, dict] = load_units(self._options, self.saved_mapping)
        self.units: Dict[str, dict] = {k: dict(v) for k, v in self.saved_units.items()}

        outer = QHBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 14)
        outer.setSpacing(16)

        main = QVBoxLayout()
        main.setSpacing(12)
        outer.addLayout(main, 1)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("Field mapping", "h1"))
        titles.addWidget(label(
            "Choose which Inventor properties are written to Odoo. Anything not listed is ignored. "
            "Hover a row for details.", "muted", wrap=True))
        head.addLayout(titles, 1)
        self.dirty_chip = Chip("Unsaved changes", "warn")
        self.dirty_chip.hide()
        head.addWidget(self.dirty_chip, 0, Qt.AlignTop)
        self.refresh_button = button("Refresh Odoo fields", icon=make_icon("refresh", C.INK_2),
                                     on_click=self.refresh_fields)
        self.refresh_button.setToolTip("Reload the product fields from Odoo (e.g. after adding a custom field).")
        if fields_loader is None:          # hide only: showing a parentless button flashes a window
            self.refresh_button.hide()
        head.addWidget(self.refresh_button, 0, Qt.AlignTop)
        self.preview_button = button("Preview mapping", icon=make_icon("eye", C.INK_2),
                                     on_click=self.open_preview)
        self.preview_button.setToolTip("See how Inventor data flows into Odoo, per part.")
        head.addWidget(self.preview_button, 0, Qt.AlignTop)
        self.add_button = button("+  Add mapping", variant="primary", on_click=self._open_add)
        head.addWidget(self.add_button, 0, Qt.AlignTop)
        main.addLayout(head)

        self.banner = Banner()
        if fields_error:
            self.banner.show_message("error", "Could not load Odoo fields", fields_error)
        main.addWidget(self.banner)

        table = card()
        tl = QVBoxLayout(table)
        tl.setContentsMargins(16, 10, 16, 12)
        tl.setSpacing(0)

        colhead = QHBoxLayout()
        colhead.setContentsMargins(8, 4, 8, 8)
        colhead.setSpacing(10)
        colhead.addWidget(label("INVENTOR PROPERTY", "section"), 1)
        arrow_space = label("→")
        arrow_space.setStyleSheet("color: transparent;")
        colhead.addWidget(arrow_space)
        colhead.addWidget(label("ODOO FIELD", "section"), 1)
        ul = label("UNIT", "section")
        ul.setFixedWidth(COL_UNIT_W)
        ul.setToolTip("The unit the Inventor value is in. On the Bill of Materials › Quantity row it "
                      "becomes the unit of the raw-material BoM line.")
        colhead.addWidget(ul)
        ex = label("EXAMPLE", "section")
        ex.setFixedWidth(COL_EXAMPLE_W)
        colhead.addWidget(ex)
        stl = label("STATUS", "section")
        stl.setFixedWidth(COL_STATUS_W)
        stl.setAlignment(Qt.AlignCenter)
        colhead.addWidget(stl)
        gap = QWidget()
        gap.setFixedWidth(2 * 36 + 10)
        colhead.addWidget(gap)
        tl.addLayout(colhead)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {C.LINE}; border: none;")
        tl.addWidget(line)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; }")
        holder = QWidget()
        holder.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(holder)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(0)

        self.empty_state = QWidget()
        el = QVBoxLayout(self.empty_state)
        el.setContentsMargins(0, 40, 0, 24)
        el.setSpacing(8)
        t1 = label("No mappings yet", "h3")
        t1.setAlignment(Qt.AlignCenter)
        el.addWidget(t1)
        n_with_values = sum(1 for s in stats.values() if s.count)
        t2 = label(
            f"This assembly has {len(stats)} custom properties ({n_with_values} with values). "
            "Add the ones you want in Odoo.", "muted", wrap=True)
        t2.setAlignment(Qt.AlignCenter)
        el.addWidget(t2)
        self.empty_add = button("+  Add mapping", on_click=lambda: self._open_add(self.empty_add))
        er = QHBoxLayout()
        er.addStretch(1)
        er.addWidget(self.empty_add)
        er.addStretch(1)
        el.addLayout(er)
        self.rows_layout.addWidget(self.empty_state)
        self.rows_layout.addStretch(1)
        self.scroll.setWidget(holder)
        tl.addWidget(self.scroll, 1)
        main.addWidget(table, 1)

        # Side panel
        side = QVBoxLayout()
        side.setSpacing(12)
        outer.addLayout(side)

        summary = card()
        summary.setFixedWidth(280)
        sl = QVBoxLayout(summary)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(6)
        sl.addWidget(label("MAPPINGS", "section"))
        row = QHBoxLayout()
        self.mapped_value = label("0", "kpi")
        row.addWidget(self.mapped_value)
        self.mapped_of = label("", "muted")
        row.addWidget(self.mapped_of, 1, Qt.AlignBottom)
        sl.addLayout(row)
        self.summary_note = label("", "small", wrap=True)
        sl.addWidget(self.summary_note)
        self.fields_note = label("", "small", wrap=True)
        sl.addWidget(self.fields_note)
        self.save_button = button("Save mapping", variant="primary", icon=make_icon("save", "#FFFFFF"),
                                  on_click=self.save)
        sl.addSpacing(4)
        sl.addWidget(self.save_button)
        side.addWidget(summary)

        always = card()
        always.setFixedWidth(280)
        a = QVBoxLayout(always)
        a.setContentsMargins(16, 14, 16, 14)
        a.setSpacing(6)
        a.addWidget(label("ALWAYS SENT", "section"))
        a.addWidget(label("Written on every push unless a mapping targets the same field.", "small", wrap=True))
        self.default_labels = {}
        for fname, title, source in DEFAULT_WRITES:
            r = QHBoxLayout()
            t = label(title)
            t.setStyleSheet("font-weight: 600;")
            r.addWidget(t)
            r.addStretch(1)
            s = label(source, "small")
            r.addWidget(s)
            a.addLayout(r)
            self.default_labels[fname] = s
        side.addWidget(always)

        side.addStretch(1)

        self._rebuild_rows()
        if self._issues and not fields_error:
            self._show_issue_banner()

    # ------------------------------------------------------------------
    # Data for the popover lists
    def property_items(self, editing_prop: str = "") -> List[dict]:
        used = {p for p in self.mapping if p != editing_prop}
        with_values, empty = [], []
        for name, st in self.stats.items():
            sample = display_value(st.values[0]) if st.values else ""
            parts = f"{st.count} part{'s' if st.count != 1 else ''}"
            subtitle = f"{st.kind}  ·  {parts}" + (f"  ·  e.g. {_short(sample, 40)}" if sample else "")
            shown = english_label(name)
            entry = {
                "key": name,
                "title": shown if shown == name else f"{shown}   ({name})",
                "subtitle": subtitle,
                "tooltip": f"Inventor property: {name}" +
                           ("\nValues: " + ", ".join(_short(v, 30) for v in st.values[:8]) if st.values else ""),
            }
            if name in used:
                entry["enabled"] = False
                entry["subtitle"] += f"  ·  already mapped to {self._field_label(self.mapping[name])}"
            (with_values if st.count else empty).append(entry)
        with_values.sort(key=lambda e: e["title"].lower())
        empty.sort(key=lambda e: e["title"].lower())
        out: List[dict] = []
        if with_values:
            out.append({"header": f"Has values in this assembly ({len(with_values)})"})
            out += with_values
        if empty:
            out.append({"header": f"No values in this assembly ({len(empty)})"})
            out += empty
        return out

    def field_items(self, prop: str, editing_prop: str = "", parent: str = "") -> List[dict]:
        """Odoo-style field list. ``parent`` = "" shows product fields, with
        relational containers (e.g. Vendors ›) that open their sub-fields;
        ``parent`` = "seller_ids" shows that container's sub-fields."""
        if not self.odoo_fields:
            return [{"header": "Odoo fields not loaded - use “Refresh Odoo fields”"}]
        st = self.stats.get(prop)
        kind = st.kind if st else None
        filter_kind = "Text" if kind == "Unknown" else kind
        used = {f: p for p, f in self.mapping.items() if p not in (prop, editing_prop)}

        def entry_for(fname: str, meta: dict, title: str, tech: str) -> dict:
            help_text = (meta.get("help") or "").strip()
            ftype = meta.get("type")
            return {
                "key": fname,
                "title": f"{title}   ·   {tech}",
                "subtitle": f"{_type_name(ftype)} ({ftype})" + (f"  ·  {_short(help_text, 60)}" if help_text else ""),
                "tooltip": f"Odoo field: {fname}\nType: {_type_name(ftype)} ({ftype})"
                           + (f"\n\n{help_text}" if help_text else ""),
            }

        fits, others = [], []
        containers: Dict[str, dict] = {}
        for fname, meta in sorted(self.odoo_fields.items(), key=lambda kv: (kv[1].get("string") or kv[0]).lower()):
            f_parent = meta.get("parent", "")
            if f_parent != parent:
                if not parent and f_parent and f_parent not in containers:
                    containers[f_parent] = meta
                continue
            if parent:
                e = entry_for(fname, meta, meta.get("sub_string") or fname, fname.split(".", 1)[1])
            else:
                e = entry_for(fname, meta, meta.get("string") or fname, fname)
            if fname in used:
                e["enabled"] = False
                e["subtitle"] += f"  ·  used by {english_label(used[fname])}"
            if filter_kind and not kind_fits(filter_kind, meta.get("type")):
                e["enabled"] = False
                others.append(e)
            else:
                fits.append(e)

        if kind == "Unknown":
            heading = "Text fields (no values to check yet)"
        elif kind:
            heading = f"Can store {kind} values"
        else:
            heading = "Fields"
        out: List[dict] = []
        if parent:
            label_p = next((m.get("parent_string") for m in self.odoo_fields.values()
                            if m.get("parent") == parent), parent)
            out.append({"key": "__back__", "title": "‹  Back to product fields",
                        "subtitle": "Product (product.template)"})
            out.append({"header": f"{label_p} › {heading} ({len(fits)})"})
        else:
            if containers:
                out.append({"header": "Related records"})
                for c_name, c_meta in sorted(containers.items(), key=lambda kv: kv[1].get("parent_string", kv[0])):
                    n_sub = sum(1 for m in self.odoo_fields.values() if m.get("parent") == c_name)
                    spec = RELATIONAL.get(c_name, {})
                    tech = (f"{c_name} (one2many)" if spec.get("kind") == "line"
                            else "BoM operation" if spec.get("kind") == "operation" else "BoM line")
                    out.append({"key": f"__open__:{c_name}",
                                "title": f"{c_meta.get('parent_string') or c_name}   ›",
                                "subtitle": f"{tech} · {n_sub} fields · {spec.get('hint', '')}",
                                "tooltip": spec.get("help") or "Open to choose a field."})
            out.append({"header": f"{heading} ({len(fits)})"})
        out += fits
        if others:
            out.append({"header": f"Other types - not compatible ({len(others)})"})
            out += others
        if parent == "seller_ids":
            out.append({"key": "__info__", "title": "Fields of the vendor record itself (email, address…)",
                        "subtitle": "can't be edited from Inventor - only the vendor line on the product",
                        "enabled": False})
        return out

    # ------------------------------------------------------------------
    # Details (hover card + popover confirm step)
    def _field_label(self, fname: str) -> str:
        meta = self.odoo_fields.get(fname)
        return (meta.get("string") or fname) if meta else fname

    def _convert_samples(self, prop: str, fname: str, limit: int = 3) -> List[Tuple[str, str, bool]]:
        st = self.stats.get(prop)
        meta = self.odoo_fields.get(fname) or {}
        out = []
        for v in (st.values if st else [])[:limit]:
            try:
                value = convert_value(v, meta.get("type"), meta.get("selection"))
            except ConversionError as exc:
                out.append((v, str(exc), False))
                continue
            if value is True:
                shown = "Yes"
            elif value is False:
                shown = "No"
            elif meta.get("type") == "selection":
                shown = {str(k): lbl for k, lbl in (meta.get("selection") or [])}.get(str(value), str(value))
            else:
                shown = display_value(str(value))
            out.append((v, shown, True))
        return out

    def _issues_for(self, prop: str, fname: str, candidate_old: str = "") -> List[MappingIssue]:
        mapping = {p: f for p, f in self.mapping.items() if p not in (prop, candidate_old)}
        mapping[prop] = fname
        samples = {n: s.values for n, s in self.stats.items()}
        counts = {n: s.count for n, s in self.stats.items()}
        kinds = {n: s.kind for n, s in self.stats.items()}
        issues = validate_mapping(mapping, self.odoo_fields, samples, counts, kinds)
        return [i for i in issues if prop in [p.strip() for p in (i.prop or "").split(",")]]

    def details_html(self, prop: str, fname: str, candidate_old: str = "") -> Tuple[str, bool]:
        """Rich-text details for a mapping. Returns (html, no_errors)."""
        st = self.stats.get(prop)
        meta = self.odoo_fields.get(fname)
        g, r, m = C.GREEN, C.RED, C.MUTED
        lines = [f"<b>Inventor:</b> {_esc(english_label(prop))}"
                 + (f" <span style='color:{m}'>({_esc(prop)})</span>" if english_label(prop) != prop else "")]
        if st is None:
            lines.append(f"<span style='color:{m}'>Not in this assembly - kept for other assemblies.</span>")
        else:
            lines.append(f"Type: <b>{_esc(st.kind)}</b> · {st.count} part{'s' if st.count != 1 else ''} with a value")
            if st.values:
                lines.append("Values: " + _esc(", ".join(_short(display_value(v), 28) for v in st.values[:5]))
                             + (" …" if len(st.values) > 5 else ""))
        lines.append("")
        if meta:
            lines.append(f"<b>Odoo:</b> {_esc(meta.get('string') or fname)} "
                         f"<span style='color:{m}'>({_esc(fname)})</span>")
            lines.append(f"Type: <b>{_esc(_type_name(meta.get('type')))}</b> "
                         f"<span style='color:{m}'>({_esc(meta.get('type'))})</span>")
            if meta.get("help"):
                lines.append(f"<span style='color:{m}'>{_esc(_short(meta['help'], 140))}</span>")
        else:
            note = "cannot be set from Inventor" if is_blocked(fname) else "not found in this Odoo database"
            lines.append(f"<b>Odoo:</b> {_esc(fname)} <span style='color:{r}'>- {note}</span>")
        samples = self._convert_samples(prop, fname)
        if samples:
            lines.append("")
            lines.append("<b>Will write:</b>")
            for raw, shown, ok in samples:
                if ok:
                    lines.append(f"&nbsp;&nbsp;{_esc(_short(display_value(raw), 30))} → "
                                 f"<span style='color:{g}'><b>{_esc(_short(shown, 30))}</b> ✓</span>")
                else:
                    lines.append(f"&nbsp;&nbsp;{_esc(_short(display_value(raw), 30))} → "
                                 f"<span style='color:{r}'>✗ {_esc(shown)}</span>")
        issues = self._issues_for(prop, fname, candidate_old)
        errors = [i for i in issues if i.level == "error"]
        if issues:
            lines.append("")
            for i in issues:
                color = r if i.level == "error" else C.AMBER
                lines.append(f"<span style='color:{color}'>{'✗' if i.level == 'error' else '!'} {_esc(i.message)}</span>")
        return "<br>".join(lines), not errors

    # ------------------------------------------------------------------
    # List
    def _rebuild_rows(self):
        for row in self._rows.values():
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self._rows = {}
        ordered = sorted(self.mapping.items(), key=lambda kv: english_label(kv[0]).lower())
        for prop, _f in ordered:
            row = MappingListRow(prop)
            row.edit_requested.connect(self._open_edit)
            row.delete_requested.connect(self._delete)
            row.menu_requested.connect(self._row_menu)
            row.unit_changed.connect(self._on_unit_changed)
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
            self._rows[prop] = row
        self._prune_units()
        self._fill_unit_combos()
        self._refresh()

    def _refresh(self):
        samples = {n: s.values for n, s in self.stats.items()}
        counts = {n: s.count for n, s in self.stats.items()}
        kinds = {n: s.kind for n, s in self.stats.items()}
        self._issues = validate_mapping(self.mapping, self.odoo_fields, samples, counts, kinds)
        self._row_issues = {}
        for issue in self._issues:
            for p in [x.strip() for x in issue.prop.split(",")] if issue.prop else []:
                self._row_issues.setdefault(p, []).append(issue)

        for prop, row in self._rows.items():
            fname = self.mapping[prop]
            row.prop_label.setText(_short(english_label(prop), 40))
            meta = self.odoo_fields.get(fname)
            row.field_label.setText(_short(self._field_label(fname), 40) if meta else f"⚠ {fname}")
            errors = [i for i in self._row_issues.get(prop, []) if i.level == "error"]
            conv = self._convert_samples(prop, fname, limit=1)
            if conv:
                raw, shown, ok = conv[0]
                unit = self.units.get(prop)
                if ok and unit and unit.get("name") and fname != "bom_material.product_id":
                    shown = f"{shown} {unit['name']}"
                row.example.setText(_short(shown, 30) if ok else "✗ " + _short(shown, 28))
                row.example.setStyleSheet(f"color: {C.INK if ok else C.RED}; font-size: 9pt;")
            else:
                row.example.setText("—")
                row.example.setStyleSheet(f"color: {C.MUTED}; font-size: 9pt;")
            if errors:
                chip = ("Problem", "error")
            elif prop not in self.stats:
                chip = ("Not in assembly", "muted")
            elif (self.saved_mapping.get(prop) != fname
                  or self.units.get(prop) != self.saved_units.get(prop)):
                chip = ("Unsaved", "brand")
            else:
                chip = ("Saved", "ok")
            row.status.setText(chip[0])
            row.status.set_kind(chip[1])
            details, _ok = self.details_html(prop, fname, candidate_old=prop)
            row.setToolTip(details)

        self.empty_state.setVisible(not self._rows)
        n = len(self.mapping)
        problems = sum(1 for p in self.mapping if any(i.level == "error" for i in self._row_issues.get(p, [])))
        missing = sum(1 for p in self.mapping if p not in self.stats)
        self.mapped_value.setText(str(n))
        self.mapped_of.setText(f"of {len(self.stats)} properties mapped" if self.stats else "mapped")
        bits = []
        if problems:
            bits.append(f"{problems} with problems")
        if missing:
            bits.append(f"{missing} not in this assembly")
        self.summary_note.setText(" · ".join(bits) if bits else ("All mappings OK" if n else "Nothing mapped yet"))
        self.summary_note.setStyleSheet(f"color: {C.RED if problems else C.MUTED}; font-size: 9pt;")
        self.fields_note.setText(f"{len(self.odoo_fields)} Odoo product fields available"
                                 if self.odoo_fields else "Odoo fields not loaded")

        targets = {}
        for prop, fld in self.mapping.items():
            targets.setdefault(fld, prop)
        for fname, _title, source in DEFAULT_WRITES:
            lbl = self.default_labels[fname]
            if fname in targets:
                lbl.setText(f"← {english_label(targets[fname])}")
                lbl.setToolTip(f"Inventor property: {targets[fname]}")
                lbl.setStyleSheet(f"color: {C.BRAND}; font-weight: 600; font-size: 9pt;")
            else:
                lbl.setText(source)
                lbl.setToolTip("")
                lbl.setStyleSheet(f"color: {C.MUTED}; font-size: 9pt;")

        self._set_dirty(self.mapping != self.saved_mapping or self.units != self.saved_units)
        if not has_errors(self._issues) and not self._fields_error:
            self.banner.clear()
        self.mapping_changed.emit()

    # ------------------------------------------------------------------
    # Actions
    def _open_popover(self, anchor: QWidget, old_prop: str = "", old_field: str = ""):
        if self._popover is not None:
            self._popover.close()
        pop = MappingPopover(self, old_prop, old_field)
        pop.done.connect(self._apply)
        pop.setAttribute(Qt.WA_DeleteOnClose, True)
        pop.destroyed.connect(lambda *_: setattr(self, "_popover", None))
        self._popover = pop
        pop.show_at(anchor)

    def open_popover_at(self, global_pos: QPoint, old_prop: str = "", old_field: str = "",
                        start_prop: str = ""):
        """Popover at a screen position (used by the mapping preview)."""
        if self._popover is not None:
            self._popover.close()
        pop = MappingPopover(self, old_prop, old_field, start_prop)
        pop.done.connect(self._apply)
        pop.setAttribute(Qt.WA_DeleteOnClose, True)
        pop.destroyed.connect(lambda *_: setattr(self, "_popover", None))
        self._popover = pop
        pop.show_at_global(global_pos)

    def assign(self, prop: str, field: str):
        """Map ``prop`` -> ``field``. Any other property currently mapped
        to that field is unmapped (one source per Odoo field)."""
        for other in [p for p, f in self.mapping.items() if f == field and p != prop]:
            self.mapping.pop(other, None)
        self.mapping[prop] = field
        self._rebuild_rows()

    def unassign(self, prop: str):
        self._delete(prop)

    def replace_mapping(self, mapping: Dict[str, str]):
        """Set the whole working mapping (undo from the preview)."""
        self.mapping = {k: v for k, v in mapping.items() if v}
        self._rebuild_rows()

    def _open_add(self, anchor: Optional[QWidget] = None):
        self._open_popover(anchor if isinstance(anchor, QWidget) else self.add_button)

    def _open_edit(self, prop: str, anchor: QWidget):
        self._open_popover(anchor, prop, self.mapping.get(prop, ""))

    def _apply(self, old_prop: str, prop: str, field: str):
        if old_prop and old_prop != prop:
            self.mapping.pop(old_prop, None)
            self.units.pop(old_prop, None)
        self.mapping[prop] = field
        self._rebuild_rows()
        row = self._rows.get(prop)
        if row is not None:
            QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(row))

    def _delete(self, prop: str):
        self.mapping.pop(prop, None)
        self.units.pop(prop, None)
        self._rebuild_rows()

    def _show_issue_banner(self):
        errors = [i for i in self._issues if i.level == "error"]
        if not errors:
            return
        body = "\n".join(f"• {english_label(i.prop) if i.prop in self.stats else i.prop} → "
                         f"{self._field_label(i.field)}: {i.message}" for i in errors[:5])
        if len(errors) > 5:
            body += f"\n…and {len(errors) - 5} more"
        self.banner.show_message(
            "error", f"{len(errors)} mapping problem{'s' if len(errors) != 1 else ''} - fix before saving", body)

    def _set_dirty(self, dirty: bool):
        self.dirty_chip.setVisible(dirty)
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirty_changed.emit(dirty)

    def refresh_fields(self):
        if self.fields_loader is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.refresh_button.setEnabled(False)
        try:
            fields = self.fields_loader()
        except Exception as exc:
            self.banner.show_message("error", "Could not load Odoo fields", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
            self.refresh_button.setEnabled(True)
        if not fields:
            self.banner.show_message("error", "Could not load Odoo fields",
                                     "Odoo returned no product fields. Check the connection and access rights.")
            return
        added = sorted(set(fields) - set(self.odoo_fields))
        self.odoo_fields = fields
        self._fields_error = None
        if self.uoms_loader is not None:
            try:
                self.uoms = self.uoms_loader() or self.uoms
            except Exception:
                pass
        self._prune_units()
        self._fill_unit_combos()
        self._refresh()
        if has_errors(self._issues):
            self._show_issue_banner()
        else:
            extra = (f" New: {', '.join(added[:5])}{'…' if len(added) > 5 else ''}."
                     if added and len(added) < len(fields) else "")
            self.banner.show_message("ok", "Odoo fields refreshed", f"{len(fields)} product fields loaded.{extra}")

    # ------------------------------------------------------------------
    # Unit per mapping row (saved in the options file with the mapping)
    def _load_options(self) -> dict:
        svc = self.mapping_service
        try:
            return svc.load_options() if svc is not None and hasattr(svc, "load_options") else {}
        except Exception:
            return {}

    def _unit_applies(self, prop: str) -> bool:
        fname = self.mapping.get(prop, "")
        return unit_applies(fname, self.odoo_fields.get(fname))

    def _prune_units(self):
        """Drop units of rows that are gone or can't carry a unit any more
        (e.g. the Odoo field was changed to a text field)."""
        for prop in list(self.units):
            if prop not in self.mapping or (self.odoo_fields and not self._unit_applies(prop)):
                self.units.pop(prop, None)

    def _unit_hint(self, prop: str) -> str:
        fname = self.mapping.get(prop, "")
        if fname.startswith("bom_material."):
            uom_prop = next((p for p, f in self.mapping.items() if f == UOM_PATH), "")
            hint = ("Unit of the raw-material BoM line (if both the Component and Quantity rows have one, "
                    "the Quantity row wins). None = the material's own unit (Odoo default); "
                    "Odoo converts between units of the same kind (e.g. g → kg).")
            if uom_prop:
                hint += (f" A part's own value of “{english_label(uom_prop)}” (mapped to Unit of measure) "
                         "wins over this unit.")
            return hint
        return ("The unit this Inventor value is in - shown in the previews. Converting it to the "
                "Odoo field's unit is planned next; the value is sent as it is today.")

    def _fill_unit_combos(self):
        for prop, row in self._rows.items():
            combo = row.unit_combo
            combo.blockSignals(True)
            combo.clear()
            if not self._unit_applies(prop):
                combo.addItem("—", None)
                combo.setEnabled(False)
                combo.setToolTip("No unit for this field: units apply to number fields and to the "
                                 "Bill of Materials › Component / Quantity rows.")
                combo.blockSignals(False)
                continue
            combo.setEnabled(True)
            combo.addItem("None", None)
            current = self.units.get(prop)
            ids = set()
            if self.uoms:
                combo.insertSeparator(combo.count())
                for u in self.uoms:
                    text = f"{u['name']}  ({u['category']})" if u.get("category") else u["name"]
                    combo.addItem(text, {"id": u["id"], "name": u["name"]})
                    ids.add(u["id"])
            if current and current.get("id") not in ids:
                # Odoo offline (or unit removed): keep showing the saved unit
                combo.addItem(f"{current.get('name') or current.get('id')}  (saved)", dict(current))
            idx = 0
            if current:
                for i in range(combo.count()):
                    data = combo.itemData(i)
                    if isinstance(data, dict) and data.get("id") == current.get("id"):
                        idx = i
                        break
            combo.setCurrentIndex(idx)
            combo.setToolTip(self._unit_hint(prop))
            combo.blockSignals(False)

    def _on_unit_changed(self, prop: str, data):
        if isinstance(data, dict) and data.get("id"):
            self.units[prop] = {"id": data["id"], "name": data.get("name") or ""}
        else:
            self.units.pop(prop, None)
        self._refresh()

    def effective_units(self) -> Dict[str, dict]:
        """Units as the push will use them (the saved ones)."""
        return {k: dict(v) for k, v in self.saved_units.items()}

    def effective_options(self) -> dict:
        """Saved units + BoM options, for the Review-parts BoM preview."""
        return {"units": self.effective_units(),
                "assembly_material": self._options.get("assembly_material", "ignore")}

    def _row_menu(self, prop: str, gpos):
        row = self._rows.get(prop)
        menu = QMenu(self)
        menu.addAction("Change Odoo field…", lambda: self._open_edit(prop, row.edit_button if row else self))
        menu.addAction("Remove mapping", lambda: self._delete(prop))
        menu.exec(gpos)

    def open_preview(self):
        """Open (or bring to front) the visual mapping preview window."""
        from .mapping_preview import MappingPreviewWindow
        if self._preview is None:
            self._preview = MappingPreviewWindow(self, self.parts, self.title)
            self._preview.setAttribute(Qt.WA_DeleteOnClose, True)
            self._preview.destroyed.connect(lambda *_: setattr(self, "_preview", None))
            self.mapping_changed.connect(self._preview.rebuild)
        self._preview.show()
        self._preview.raise_()
        self._preview.activateWindow()

    # ------------------------------------------------------------------
    # Public API used by the review dialog
    def current_mapping(self) -> Dict[str, str]:
        return dict(self.mapping)

    def is_dirty(self) -> bool:
        return self._dirty

    def effective_mapping(self) -> Dict[str, str]:
        """Mapping as the push will actually use it (the saved file)."""
        return dict(self.saved_mapping)

    def mapping_issues(self, mapping: Optional[Dict[str, str]] = None) -> List[MappingIssue]:
        """Issues for ``mapping`` (default: the SAVED mapping the push uses)."""
        samples = {n: s.values for n, s in self.stats.items()}
        counts = {n: s.count for n, s in self.stats.items()}
        kinds = {n: s.kind for n, s in self.stats.items()}
        target = self.saved_mapping if mapping is None else mapping
        return validate_mapping(target, self.odoo_fields, samples, counts, kinds)

    def field_labels(self) -> Dict[str, str]:
        labels = {f: m["string"] for f, m in self.odoo_fields.items()}
        labels.setdefault("name", "Product name")
        labels.setdefault("default_code", "Internal reference")
        labels.setdefault("standard_price", "Cost")
        return labels

    def mapped_count(self) -> int:
        return len(self.mapping)

    def save(self) -> bool:
        if self.mapping_service is None:
            self.banner.show_message("error", "Mapping storage not available in this build")
            return False
        self._refresh()
        # Never save a mapping that would damage products (e.g. a text
        # property written into 'Active' archives every product).
        if has_errors(self._issues):
            self._show_issue_banner()
            return False
        try:
            self.mapping_service.save_mapping(dict(self.mapping))
            if hasattr(self.mapping_service, "save_options"):
                # "units" replaces the old single Bill of Materials unit setting.
                self.mapping_service.save_options({
                    "units": {k: dict(v) for k, v in self.units.items()},
                    "bom_uom_mode": "", "bom_uom_id": None, "bom_uom_name": ""})
                self._options = self._load_options()
        except Exception as exc:
            self.banner.show_message("error", "Could not save the mapping", str(exc))
            return False
        self.saved_mapping = dict(self.mapping)
        self.saved_units = {k: dict(v) for k, v in self.units.items()}
        self._refresh()
        n = len(self.mapping)
        self.banner.show_message("ok", "Mapping saved",
                                 f"{n} mapping{'s' if n != 1 else ''} saved. Used on this and every future push.")
        self.saved.emit()
        return True

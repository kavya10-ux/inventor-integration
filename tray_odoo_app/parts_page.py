"""Step 4 - "Review parts": issues strip, filter toolbar, BOM tree and a
detail panel for the selected row."""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .review_model import (
    IssueGroup,
    OdooStatus,
    ReviewRow,
    effective_name,
    group_issues,
    bom_preview,
    config_warnings,
    edited_view,
    rules_view,
    walk,
    effective_code,
    effective_material,
    odoo_values_preview,
    operations_summary,
    unique_rows,
)
from .review_editor import FIELD_ROLE, OdooLookups, PartEditor
from .property_labels import display_value, english_label
from .theme import C
from .thumbnails import ThumbnailLoader
from .ui_widgets import (
    CHIP_ROLE,
    ISSUE_ROLE,
    Chip,
    PartThumb,
    TreeDelegate,
    button,
    hline,
    label,
    make_icon,
)

COL_PART, COL_DESC, COL_TYPE, COL_QTY, COL_REV, COL_MAT, COL_OPS, COL_ODOO, COL_ISSUE, COL_CAD = range(10)
HEADERS = ["PART NO", "DESCRIPTION", "TYPE", "QTY", "REVISION", "MATERIAL", "OPERATIONS", "ODOO", "", "CAD"]
HIDEABLE = {COL_DESC: "Description", COL_TYPE: "Type", COL_QTY: "Qty", COL_REV: "Revision",
            COL_MAT: "Material", COL_OPS: "Operations", COL_ODOO: "Odoo status", COL_ISSUE: "Issues"}
EDITED_MARK = "  ✎"
ROW_ROLE = Qt.UserRole + 1

STATUS_CHIP = {
    "new": ("New", "new"),
    "update": ("Update", "update"),
    "unknown": ("Not checked", "unknown"),
    "synced": ("Synced ✓", "ok"),
    "failed": ("Failed", "error"),
    "sending": ("Sending…", "brand"),
}


class IssueCard(QFrame):
    toggled = Signal(object)  # IssueGroup or None

    def __init__(self, group: IssueGroup, parent=None):
        super().__init__(parent)
        self.group = group
        self.active = False
        self.setObjectName("IssueCard")
        self.setFixedWidth(270)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(8)
        icon = label()
        color = C.RED if group.severity == "error" else C.AMBER
        icon.setPixmap(make_icon("warning", color, 16).pixmap(16, 16))
        top.addWidget(icon)
        title = label(group.title)
        title.setStyleSheet("font-weight: 700;")
        top.addWidget(title, 1)
        n = len(group.rows)
        top.addWidget(Chip(f"{n} part{'s' if n != 1 else ''}", "error" if group.severity == "error" else "warn"))
        lay.addLayout(top)
        desc = label(group.description or "", "small", wrap=True)
        lay.addWidget(desc)                       # add first: a parentless widget made
        desc.setVisible(bool(group.description))  # visible pops up as its own window
        self.action = label("Show these parts →")
        self.action.setStyleSheet(f"color: {C.BRAND}; font-weight: 600; font-size: 9pt;")
        lay.addWidget(self.action)
        self._paint()

    def set_active(self, active: bool):
        self.active = active
        self.action.setText("Showing - click to clear" if active else "Show these parts →")
        self._paint()

    def _paint(self):
        border = C.AMBER if self.active else C.LINE
        shadow = C.AMBER_SOFT if self.active else C.CARD
        self.setStyleSheet(
            f"QFrame#IssueCard {{ background: {shadow}; border: 1px solid {border}; border-radius: 10px; }}"
        )

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.toggled.emit(None if self.active else self.group)
        super().mousePressEvent(event)


class DetailPanel(QFrame):
    attach_toggled = Signal(object, bool)  # ReviewRow, checked

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumWidth(340)
        self.setMaximumWidth(460)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.scroll = scroll
        self.editor: Optional[PartEditor] = None
        inner = QWidget()
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(16, 16, 16, 16)
        self.body.setSpacing(10)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        self.thumb = PartThumb()
        self.body.addWidget(self.thumb)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = label("", "h3")
        self.title.setStyleSheet("font-size: 13pt; font-weight: 700;")
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        head.addWidget(self.title, 1)
        self.type_chip = Chip("", "part")
        self.status_chip = Chip("", "unknown")
        head.addWidget(self.type_chip)
        head.addWidget(self.status_chip)
        self.body.addLayout(head)
        self.subtitle = label("", "muted", wrap=True)
        self.body.addWidget(self.subtitle)

        self.sections = QVBoxLayout()
        self.sections.setSpacing(10)
        self.body.addLayout(self.sections)
        self.body.addStretch(1)

        foot = QFrame()
        foot.setProperty("bar", "bottom")
        foot.setStyleSheet(f"QFrame {{ border-top: 1px solid {C.LINE}; border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; }}")
        f = QVBoxLayout(foot)
        f.setContentsMargins(16, 10, 16, 12)
        f.setSpacing(8)
        self.attach = QCheckBox("Attach CAD file to this product")
        self.attach.toggled.connect(self._on_attach)
        f.addWidget(self.attach)
        self.open_button = button("Open in Odoo", icon=make_icon("external", C.INK_2))
        f.addWidget(self.open_button)
        outer.addWidget(foot)

        self._row: Optional[ReviewRow] = None
        self._open_url = ""
        self.open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._open_url)))
        self._silent = False

    def _on_thumb(self, path, pixmap):
        if path != getattr(self, "_thumb_path", None):
            return
        self.thumb.set_pixmap(pixmap)

    def _on_attach(self, checked: bool):
        if self._row is not None and not self._silent:
            self.attach_toggled.emit(self._row, checked)

    def _clear_sections(self):
        while self.sections.count():
            item = self.sections.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _section(self, title: str, pairs: List[tuple], note: str = "") -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(hline())
        lay.addSpacing(2)
        lay.addWidget(label(title.upper(), "section"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        for r, pair in enumerate(pairs):
            k, v = pair[0], pair[1]
            kl = label(k, "muted")
            kl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            kl.setMaximumWidth(140)
            kl.setWordWrap(True)
            vl = label(v if v not in (None, "") else "—", wrap=True, selectable=True)
            if len(pair) > 2 and pair[2]:
                vl.setToolTip(pair[2])
                kl.setToolTip(pair[2])
            if v and v.startswith("(drawing link:"):
                vl.setStyleSheet(f"color: {C.MUTED}; font-style: italic;")
            grid.addWidget(kl, r, 0)
            grid.addWidget(vl, r, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        if note:
            lay.addWidget(label(note, "small", wrap=True))
        return box

    def show_row(self, row: Optional[ReviewRow], status: str, existing: Optional[dict],
                 mapping: Dict[str, str], field_labels: Dict[str, str], attach: bool,
                 odoo_url: str, options: Optional[dict] = None, editor: Optional[PartEditor] = None):
        self._row = row
        self.editor = None
        self._clear_sections()
        if row is None:
            self.title.setText("Select a part")
            self.subtitle.setText("Click any row to see what will be sent to Odoo.")
            self.type_chip.hide(); self.status_chip.hide()
            self.attach.setEnabled(False)
            self.open_button.setEnabled(False)
            return
        self.type_chip.show(); self.status_chip.show()
        self.thumb.set_kind(row.is_assembly, row.ext)
        self._thumb_path = row.path
        self.thumb.set_loading(bool(row.path))
        ThumbnailLoader.instance().request(row.path, self._on_thumb)
        self.title.setText(row.part_number or "(no part number)")
        self.type_chip.setText("Assembly" if row.is_assembly else "Part")
        self.type_chip.set_kind("assembly" if row.is_assembly else "part")
        text, kind = STATUS_CHIP.get(status, STATUS_CHIP["unknown"])
        self.status_chip.setText(text)
        self.status_chip.set_kind(kind)
        n_children = len(row.children)
        sub = row.description or ""
        if row.is_assembly:
            sub += f"{' · ' if sub else ''}{n_children} component{'s' if n_children != 1 else ''}"
        if row.is_root:
            sub = ("Single part · " if not row.is_assembly else "Top-level assembly · ") + sub
        self.subtitle.setText(sub)

        # What will be written: editable (see review_editor) - or the
        # read-only preview when no editor is given.
        options = options or {}
        units = options.get("units") or {}
        if editor is not None:
            self.editor = editor
            self.sections.addWidget(editor)
        else:
            self._readonly_preview(row, status, existing, mapping, field_labels, options, units)

        if row.warnings:
            self.sections.addWidget(self._section("Issues", [("•", w) for w in row.warnings]))
        self._file_and_props(row)
        self._finish_row(row, attach, existing, odoo_url)

    def _readonly_preview(self, row, status, existing, mapping, field_labels, options, units):
        values = odoo_values_preview(row, mapping, field_labels, units)
        pairs = [(lbl, val, f"from CAD: {english_label(src)}" + (f"  ({src})" if english_label(src) != src else ""))
                 for lbl, val, src in values]
        note = ""
        if status in ("update", "synced", "failed") and existing:
            current = existing.get("name") or ""
            new_name = effective_name(row, mapping)
            if current and current != new_name:
                pairs.insert(0, ("Current name", current, "Name in Odoo today - will be replaced"))
            note = ("Sent to Odoo from this window." if status == "synced" else
                    "Existing product - these values overwrite what is in Odoo.")
        elif status == "new":
            note = "A new product will be created with these values."
        self.sections.addWidget(self._section("Will be sent to Odoo", pairs, note))

        # Bill of Materials as the push will build it (with units)
        bom_lines, bom_note = bom_preview(row, mapping, units, options.get("assembly_material", "ignore"))
        if bom_lines or bom_note:
            self.sections.addWidget(self._section("Bill of Materials (preview)", bom_lines, bom_note))

    def _file_and_props(self, row):
        file_pairs = [("File", row.filename), ("Configuration", row.configuration), ("Path", row.path)]
        if not row.is_root:
            file_pairs.insert(1, ("Qty", f"{row.qty:g}"))
        self.sections.addWidget(self._section("File", file_pairs))

        # English labels for the display; the Inventor name (used for
        # mapping and push) is kept in the tooltip.
        props = sorted(
            ((english_label(k), display_value(v), f"Inventor property: {k}")
             for k, v in row.props.items() if (v or "").strip()),
            key=lambda t: t[0].lower(),
        )
        if props:
            shown = props[:16]
            note = f"+ {len(props) - len(shown)} more properties (hover the Description column)" if len(props) > len(shown) else ""
            self.sections.addWidget(self._section(f"CAD properties ({len(props)})", shown, note))

    def _finish_row(self, row, attach, existing, odoo_url):
        self._silent = True
        self.attach.setEnabled(True)
        self.attach.setChecked(attach)
        if row.is_root and not row.is_assembly:
            self.attach.setText("Attach this part's CAD file (.ipt)")
        elif row.is_root:
            self.attach.setText("Attach the assembly's own CAD file")
        else:
            self.attach.setText("Attach CAD file to this product")
        self._silent = False

        tmpl_id = (existing or {}).get("id")
        self._open_url = (
            f"{odoo_url.rstrip('/')}/web#id={tmpl_id}&model=product.template&view_type=form"
            if tmpl_id and odoo_url else ""
        )
        self.open_button.setEnabled(bool(self._open_url))
        self.open_button.setToolTip("" if self._open_url else "Available once the product exists in Odoo")


class PartsPage(QWidget):
    attach_changed = Signal()
    refresh_requested = Signal()
    edits_changed = Signal()

    def __init__(self, root: ReviewRow, odoo_url: str,
                 mapping_provider: Callable[[], Dict[str, str]],
                 labels_provider: Callable[[], Dict[str, str]], parent=None,
                 options_provider: Optional[Callable[[], dict]] = None,
                 fields_provider: Optional[Callable[[], Dict[str, dict]]] = None,
                 lookups: Optional[OdooLookups] = None,
                 rules_provider: Optional[Callable[[], list]] = None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.root = root
        # Enabled rules from the Rules tab (applied before review edits).
        self.rules_provider = rules_provider
        self.odoo_url = odoo_url
        self.mapping_provider = mapping_provider
        self.labels_provider = labels_provider
        self.options_provider = options_provider
        self.fields_provider = fields_provider
        self.lookups = lookups
        # Values changed in the review, per unique part:
        # {row.key: {odoo_field_path: value}} - handed to the push.
        self.edits: Dict[tuple, Dict[str, str]] = {}
        # "+ Add operation" slots not filled in yet, per part.
        self.pending_ops: Dict[tuple, Set[int]] = {}
        self.status = OdooStatus()
        self.issue_filter: Optional[IssueGroup] = None
        self._items_by_key: Dict[tuple, List[QTreeWidgetItem]] = {}
        self._syncing = False
        self._locked = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 14)
        lay.setSpacing(12)

        # Header
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("Review parts", "h1"))
        titles.addWidget(label("Check what will be created or updated in Odoo before pushing.", "muted"))
        head.addLayout(titles, 1)
        self.chip_new = Chip("", "new")
        self.chip_upd = Chip("", "update")
        self.chip_unknown = Chip("Odoo status not checked", "unknown")
        self.chip_issues = Chip("", "warn")
        self.chip_synced = Chip("", "ok")
        self.chip_failed = Chip("", "error")
        for chip in (self.chip_new, self.chip_upd, self.chip_synced, self.chip_failed,
                     self.chip_unknown, self.chip_issues):
            head.addWidget(chip, 0, Qt.AlignTop)
        lay.addLayout(head)

        # Issues strip - built from the configuration checks and rebuilt
        # whenever the mapping or a review edit changes them.
        self.issue_groups: List[IssueGroup] = []
        self.issue_cards: List[IssueCard] = []
        self.issue_strip = QScrollArea()
        self.issue_strip.setWidgetResizable(True)
        self.issue_strip.setFrameShape(QFrame.NoFrame)
        self.issue_strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.issue_strip.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        lay.addWidget(self.issue_strip)
        self._recompute_warnings()
        self._rebuild_issue_strip()

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search part no, description, material, file…")
        self.search.addAction(make_icon("search", C.MUTED), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.apply_filters)
        bar.addWidget(self.search, 1)
        self.type_filter = QComboBox()
        self.type_filter.addItems(["All types", "Parts", "Assemblies"])
        self.type_filter.currentIndexChanged.connect(self.apply_filters)
        bar.addWidget(self.type_filter)
        self.status_filter = QComboBox()
        self.status_filter.addItems(["All Odoo status", "New", "Update", "Synced now", "Failed",
                                     "Edited in review"])
        self.status_filter.currentIndexChanged.connect(self.apply_filters)
        bar.addWidget(self.status_filter)
        self.refresh_button = button("Refresh", icon=make_icon("refresh", C.INK_2),
                                     on_click=self.refresh_requested.emit)
        self.refresh_button.setToolTip("Re-read product status from Odoo")
        bar.addWidget(self.refresh_button)
        self.expand_button = button("Expand all", icon=make_icon("expand", C.INK_2))
        self.expand_button.clicked.connect(self._toggle_expand)
        bar.addWidget(self.expand_button)
        self.columns_button = button("Columns", icon=make_icon("list", C.INK_2))
        self.columns_button.clicked.connect(self._show_columns_menu)
        bar.addWidget(self.columns_button)
        lay.addLayout(bar)

        self.filter_note = QHBoxLayout()
        self.filter_chip = Chip("", "warn")
        self.filter_clear = button("Clear filter", variant="link", size="sm", on_click=lambda: self.set_issue_filter(None))
        self.filter_note.addWidget(self.filter_chip)
        self.filter_note.addWidget(self.filter_clear)
        self.filter_note.addStretch(1)
        self.filter_chip.hide(); self.filter_clear.hide()
        lay.addLayout(self.filter_note)

        # Tree + detail
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(HEADERS))
        self.tree.setHeaderLabels(HEADERS)
        self.tree.setItemDelegate(TreeDelegate(self.tree))
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setIndentation(18)
        self.tree.setUniformRowHeights(True)
        self.tree.setAnimated(True)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(COL_PART, QHeaderView.Interactive)
        hdr.setSectionResizeMode(COL_DESC, QHeaderView.Stretch)
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for col, width in ((COL_PART, 170), (COL_TYPE, 92), (COL_QTY, 46), (COL_REV, 76),
                           (COL_MAT, 130), (COL_OPS, 170), (COL_ODOO, 96), (COL_ISSUE, 30), (COL_CAD, 44)):
            self.tree.setColumnWidth(col, width)
        self.tree.setColumnHidden(COL_REV, True)
        hdr.setContextMenuPolicy(Qt.CustomContextMenu)
        hdr.customContextMenuRequested.connect(lambda pos: self._show_columns_menu(hdr.mapToGlobal(pos)))
        self.tree.itemSelectionChanged.connect(self._on_selection)
        self.tree.itemChanged.connect(self._on_item_changed)
        split.addWidget(self.tree)

        self.detail = DetailPanel()
        self.detail.attach_toggled.connect(self._on_detail_attach)
        split.addWidget(self.detail)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([820, 400])
        lay.addWidget(split, 1)

        self._populate()
        self._update_header()
        self._expanded = False
        top = self.tree.topLevelItem(0)
        if top is not None:
            self.tree.setCurrentItem(top)

    # ------------------------------------------------------------------
    def _populate(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        self._items_by_key.clear()
        top = self._make_item(self.root)
        self.tree.addTopLevelItem(top)
        self.tree.expandToDepth(1)
        self.tree.blockSignals(False)

    def _make_item(self, row: ReviewRow) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(0, ROW_ROLE, row)
        item.setText(COL_PART, row.part_number)
        f = item.font(COL_PART)
        if row.is_assembly:
            f.setBold(True)
            item.setFont(COL_PART, f)
        item.setToolTip(COL_PART, row.path or row.filename)
        desc = row.description if row.description and row.description != row.part_number else ""
        item.setText(COL_DESC, desc or "no description")
        if not desc:
            item.setForeground(COL_DESC, Qt.gray)
        item.setToolTip(
            COL_DESC,
            "\n".join(f"{english_label(k)}: {display_value(v)}" for k, v in row.props.items())
            or "No custom properties",
        )
        item.setData(COL_TYPE, CHIP_ROLE, ("Assembly", "assembly") if row.is_assembly else ("Part", "part"))
        item.setText(COL_QTY, "" if row.is_root else f"{row.qty:g}")
        item.setTextAlignment(COL_QTY, Qt.AlignCenter)
        if row.qty > 1:
            fq = item.font(COL_QTY); fq.setBold(True); item.setFont(COL_QTY, fq)
        item.setText(COL_REV, row.revision or "")
        if row.is_assembly and not row.material:
            item.setText(COL_MAT, "—")
            item.setForeground(COL_MAT, Qt.gray)
        else:
            item.setText(COL_MAT, row.material or "not set")
            if not row.material:
                item.setForeground(COL_MAT, Qt.gray)
        item.setData(COL_ODOO, CHIP_ROLE, STATUS_CHIP["unknown"])
        self._apply_effective(item, row)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(COL_CAD, Qt.Unchecked)
        item.setToolTip(COL_CAD, "Upload this part's Inventor file as an attachment on its product and BOM.")
        self._items_by_key.setdefault(row.key, []).append(item)
        for child in row.children:
            item.addChild(self._make_item(child))
        return item

    # ------------------------------------------------------------------
    # Review edits: values the push will send (Inventor + edits)
    # ------------------------------------------------------------------
    def _effective(self, row: ReviewRow):
        return edited_view(row, self.mapping_provider(), self.edits.get(row.key), self._rules())

    def _rules(self) -> list:
        return list(self.rules_provider() or []) if self.rules_provider else []

    def _code(self, row: ReviewRow) -> str:
        return effective_code(*self._effective(row))

    def _status(self, row: ReviewRow) -> str:
        """Odoo chip for a row: session markers by Part No, New/Update by the
        Internal Reference that will actually be sent (it can be edited)."""
        if row.part_number in self.status.failed:
            return "failed"
        if row.part_number in self.status.pushed:
            return "synced"
        return self.status.base_status(self._code(row))

    def _apply_effective(self, item: QTreeWidgetItem, row: ReviewRow):
        view, vmap = self._effective(row)
        edits = self.edits.get(row.key) or {}
        code = effective_code(view, vmap)
        item.setText(COL_PART, (code or row.part_number) + (EDITED_MARK if edits else ""))
        tip = row.path or row.filename
        if edits:
            tip += "\n\nEdited in review: " + ", ".join(sorted(edits))
            item.setForeground(COL_PART, QColor(C.BRAND))
        else:
            item.setData(COL_PART, Qt.ForegroundRole, None)
        item.setToolTip(COL_PART, tip)
        name = effective_name(view, vmap)
        desc = name if name and name != code else ""
        item.setText(COL_DESC, desc or "no description")
        if desc:
            item.setData(COL_DESC, Qt.ForegroundRole, None)
        else:
            item.setForeground(COL_DESC, Qt.gray)
        mat = effective_material(view, vmap)
        if row.is_assembly and not mat:
            item.setText(COL_MAT, "—")
            item.setForeground(COL_MAT, Qt.gray)
        else:
            item.setText(COL_MAT, mat or "not set")
            if mat:
                item.setData(COL_MAT, Qt.ForegroundRole, None)
            else:
                item.setForeground(COL_MAT, Qt.gray)
        if row.warnings:
            item.setData(COL_ISSUE, ISSUE_ROLE, list(row.warnings))
            item.setToolTip(COL_ISSUE, "\n".join(row.warnings))
        else:
            item.setData(COL_ISSUE, ISSUE_ROLE, None)
            item.setToolTip(COL_ISSUE, "")
        ops = operations_summary(view, vmap)
        item.setText(COL_OPS, ops or "—")
        item.setToolTip(COL_OPS, ops.replace(" · ", "\n") if ops else "No operations")
        if ops:
            item.setData(COL_OPS, Qt.ForegroundRole, None)
        else:
            item.setForeground(COL_OPS, Qt.gray)

    # ------------------------------------------------------------------
    # Warnings from the real configuration (mapping + review edits)
    # ------------------------------------------------------------------
    def _recompute_warnings(self):
        """row.warnings = scan warnings + configuration checks, for every row
        (several tree rows can share one part)."""
        options = self.options_provider() if self.options_provider else {}
        per_key: Dict[tuple, List[str]] = {}
        codes: Dict[str, List[ReviewRow]] = {}
        for r in unique_rows(self.root):
            view, vmap = self._effective(r)
            per_key[r.key] = list(r.scan_warnings) + config_warnings(view, vmap, options)
            code = effective_code(view, vmap)
            if code:
                codes.setdefault(code, []).append(r)
        for code, rows in codes.items():
            if len(rows) < 2:
                continue
            names = ", ".join((r.filename or r.part_number) for r in rows[:3])
            msg = (f"Same Internal Reference “{code}” on {len(rows)} different files ({names}) - "
                   "they will be pushed as one Odoo product.")
            for r in rows:
                per_key[r.key].append(msg)
        for r in walk(self.root):
            r.warnings = list(per_key.get(r.key, r.scan_warnings))

    def _rebuild_issue_strip(self):
        active = self.issue_filter.code if getattr(self, "issue_filter", None) is not None else None
        self.issue_groups = group_issues(unique_rows(self.root))
        self.issue_cards = []
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 4)
        row.setSpacing(10)
        for g in self.issue_groups:
            c = IssueCard(g)
            c.toggled.connect(self.set_issue_filter)
            self.issue_cards.append(c)
            row.addWidget(c)
        row.addStretch(1)
        self.issue_strip.setWidget(holder)
        self.issue_strip.setVisible(bool(self.issue_cards))
        if self.issue_cards:
            self.issue_strip.setFixedHeight(max(c.sizeHint().height() for c in self.issue_cards) + 8)
        if active is not None and hasattr(self, "tree"):
            match = next((g for g in self.issue_groups if g.code == active), None)
            self.set_issue_filter(match)

    def refresh_effective(self):
        """Re-draw every row's values (after edits or a mapping change)."""
        self._recompute_warnings()
        self._rebuild_issue_strip()
        self.tree.blockSignals(True)
        for it in self._iter_items():
            self._apply_effective(it, it.data(0, ROW_ROLE))
        self.tree.blockSignals(False)
        if self.status.ok or self.status.pushed or self.status.failed:
            for it in self._iter_items():
                it.setData(COL_ODOO, CHIP_ROLE, STATUS_CHIP[self._status(it.data(0, ROW_ROLE))])
        self._update_header()

    def _on_edited(self, row: ReviewRow, changes: dict):
        # Deferred: the editor that sent the signal is replaced below.
        QTimer.singleShot(0, lambda: self.set_edits(row.key, changes))

    def set_edits(self, key: tuple, changes: Dict[str, Optional[str]]):
        """``changes`` = {field: value}; ``None`` = back to Inventor."""
        current = dict(self.edits.get(key) or {})
        for fld, value in (changes or {}).items():
            if value is None:
                current.pop(fld, None)
            else:
                current[fld] = value
        if current:
            self.edits[key] = current
        else:
            self.edits.pop(key, None)
        self.refresh_effective()
        self.apply_filters()
        self._rerender_detail()
        self.edits_changed.emit()

    def reset_all_edits(self):
        self.edits.clear()
        self.pending_ops.clear()
        self.refresh_effective()
        self._rerender_detail()
        self.edits_changed.emit()

    def edits_snapshot(self) -> Dict[tuple, Dict[str, str]]:
        """Edits for the push (a copy - the push runs on another thread)."""
        return {k: dict(v) for k, v in self.edits.items() if v}

    def edited_count(self) -> int:
        return sum(1 for v in self.edits.values() if v)

    def effective_codes(self) -> List[str]:
        """Internal References that will be sent, plus the Inventor Part
        Nos (for the Odoo New/Update lookup)."""
        codes = set()
        for r in unique_rows(self.root):
            codes.add(r.part_number)
            codes.add(self._code(r))
        return sorted(c for c in codes if c)

    def _rerender_detail(self):
        """Rebuild the right panel, keeping its scroll position and the
        field the user moved to."""
        focus_field = None
        w = QApplication.focusWidget()
        hops = 0
        while w is not None and hops < 4:
            focus_field = w.property(FIELD_ROLE)
            if focus_field:
                break
            w = w.parentWidget()
            hops += 1
        bar = self.detail.scroll.verticalScrollBar()
        pos = bar.value()
        self._on_selection()
        QTimer.singleShot(0, lambda: bar.setValue(pos))
        if focus_field and self.detail.editor is not None:
            self.detail.editor.focus_field(focus_field)

    def _iter_items(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            yield it
            stack.extend(it.child(i) for i in range(it.childCount()))

    # ------------------------------------------------------------------
    # Odoo status
    # ------------------------------------------------------------------
    def set_odoo_status(self, status: OdooStatus):
        self.status = status
        for it in self._iter_items():
            row: ReviewRow = it.data(0, ROW_ROLE)
            it.setData(COL_ODOO, CHIP_ROLE, STATUS_CHIP[self._status(row)])
        self._update_header()
        self._on_selection()
        self.apply_filters()

    def mark_part(self, part_number: str, state: str):
        """Live update of one part's Odoo chip (e.g. "sending", "synced",
        "failed") without a round trip to Odoo."""
        chip = STATUS_CHIP.get(state)
        if chip is None:
            return
        for it in self._iter_items():
            row: ReviewRow = it.data(0, ROW_ROLE)
            if row.part_number == part_number:
                it.setData(COL_ODOO, CHIP_ROLE, chip)

    def set_locked(self, locked: bool):
        """Read-only while a push runs: browsing stays possible, but the
        CAD ticks (already handed to the push) can't change."""
        self._locked = locked
        self.refresh_button.setEnabled(not locked)
        self.detail.attach.setEnabled(not locked)
        if self.detail.editor is not None:
            self.detail.editor.setEnabled(not locked)
        flags_on = not locked
        for it in self._iter_items():
            if flags_on:
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            else:
                it.setFlags(it.flags() & ~Qt.ItemIsUserCheckable)

    def counts(self):
        rows = unique_rows(self.root)
        by_code = {}
        for r in rows:
            by_code.setdefault(self._code(r), r)
        codes = set(by_code)
        new = sum(1 for c in codes if self.status.base_status(c) == "new")
        upd = sum(1 for c in codes if self.status.base_status(c) == "update")
        synced = sum(1 for r in by_code.values() if r.part_number in self.status.pushed)
        failed = sum(1 for r in by_code.values() if r.part_number in self.status.failed)
        issues_parts = sum(1 for r in rows if r.warnings)
        return {"unique": len(codes), "new": new, "update": upd, "synced": synced, "failed": failed,
                "issue_parts": issues_parts,
                "issue_groups": len(self.issue_groups),
                "edited": self.edited_count()}

    def _update_header(self):
        c = self.counts()
        known = self.status.ok
        self.chip_new.setText(f"{c['new']} New")
        self.chip_upd.setText(f"{c['update']} Update")
        self.chip_new.setVisible(known)
        self.chip_upd.setVisible(known)
        self.chip_unknown.setVisible(not known)
        if not known and self.status.error:
            self.chip_unknown.setToolTip(self.status.error)
        self.chip_synced.setText(f"{c['synced']} synced now")
        self.chip_synced.setVisible(c["synced"] > 0)
        self.chip_failed.setText(f"{c['failed']} failed")
        self.chip_failed.setVisible(c["failed"] > 0)
        checked = self.status.checked_at
        self.refresh_button.setToolTip(
            f"Re-read product status from Odoo (last checked {checked})" if checked
            else "Re-read product status from Odoo")
        self.chip_issues.setText(f"{c['issue_parts']} with issues")
        self.chip_issues.setVisible(c["issue_parts"] > 0)

    # ------------------------------------------------------------------
    # Filtering
    # ------------------------------------------------------------------
    def set_issue_filter(self, group: Optional[IssueGroup]):
        self.issue_filter = group
        for c in self.issue_cards:
            c.set_active(group is not None and c.group is group)
        if group is None:
            self.filter_chip.hide(); self.filter_clear.hide()
        else:
            self.filter_chip.setText(f"Filtered: {group.title} ({len(group.rows)})")
            self.filter_chip.show(); self.filter_clear.show()
        self.apply_filters()

    def _row_matches(self, row: ReviewRow) -> bool:
        text = self.search.text().strip().lower()
        if text:
            hay = " ".join([row.part_number, row.description, row.material, row.filename]).lower()
            if text not in hay:
                return False
        t = self.type_filter.currentIndex()
        if t == 1 and row.is_assembly:
            return False
        if t == 2 and not row.is_assembly:
            return False
        s = self.status_filter.currentIndex()
        if s:
            if s == 5:
                if not self.edits.get(row.key):
                    return False
            elif s in (1, 2):
                if self.status.base_status(self._code(row)) != ("new" if s == 1 else "update"):
                    return False
            elif self._status(row) != ("synced" if s == 3 else "failed"):
                return False
        if self.issue_filter is not None and row.key not in {r.key for r in self.issue_filter.rows}:
            return False
        return True

    def _filters_active(self) -> bool:
        return bool(self.search.text().strip() or self.type_filter.currentIndex()
                    or self.status_filter.currentIndex() or self.issue_filter is not None)

    def apply_filters(self):
        active = self._filters_active()

        def visit(item: QTreeWidgetItem) -> bool:
            row: ReviewRow = item.data(0, ROW_ROLE)
            any_child = False
            for i in range(item.childCount()):
                if visit(item.child(i)):
                    any_child = True
            own = self._row_matches(row) if active else True
            visible = own or any_child
            item.setHidden(not visible)
            if active and any_child:
                item.setExpanded(True)
            # dim ancestors that only show because of a matching child
            return visible

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))

    def _toggle_expand(self):
        self._expanded = not self._expanded
        if self._expanded:
            self.tree.expandAll()
            self.expand_button.setText("Collapse all")
        else:
            self.tree.collapseAll()
            top = self.tree.topLevelItem(0)
            if top:
                top.setExpanded(True)
            self.expand_button.setText("Expand all")

    def _show_columns_menu(self, pos=None):
        menu = QMenu(self)
        for col, name in HIDEABLE.items():
            act = QAction(name, menu)
            act.setCheckable(True)
            act.setChecked(not self.tree.isColumnHidden(col))
            act.toggled.connect(lambda on, c=col: self.tree.setColumnHidden(c, not on))
            menu.addAction(act)
        if pos is None or isinstance(pos, bool):
            pos = self.columns_button.mapToGlobal(self.columns_button.rect().bottomLeft())
        menu.exec(pos)

    # ------------------------------------------------------------------
    # Selection / detail
    # ------------------------------------------------------------------
    def _on_selection(self):
        # Rebuilt in one go: no half-built panel painted in between.
        self.detail.setUpdatesEnabled(False)
        try:
            self._show_selection()
        finally:
            self.detail.setUpdatesEnabled(True)

    def _show_selection(self):
        items = self.tree.selectedItems()
        row = items[0].data(0, ROW_ROLE) if items else None
        if row is None:
            self.detail.show_row(None, "unknown", None, {}, {}, False, self.odoo_url)
            return
        status = self._status(row)
        code = self._code(row)
        existing = self.status.existing.get(code) or self.status.existing.get(row.part_number)
        attach = items[0].checkState(COL_CAD) == Qt.Checked
        options = self.options_provider() if self.options_provider else {}
        mapping = self.mapping_provider()
        if status == "synced":
            note = "Sent to Odoo from this window."
        elif status in ("update", "failed"):
            note = "Existing product - these values overwrite what is in Odoo. Change any value for this part only."
        elif status == "new":
            note = "A new product will be created with these values. Change any value for this part only."
        else:
            note = ""
        existing_name = (existing or {}).get("name") or "" if status in ("update", "synced", "failed") else ""
        conflicts = [r.filename or r.part_number for r in unique_rows(self.root)
                     if r.key != row.key and code and self._code(r) == code]
        # The editor starts from the values AFTER the Rules tab (its "reset"
        # goes back to those) and shows which rule set a value.
        rule_row, rule_map, rule_res = rules_view(row, mapping, self._rules())
        editor = PartEditor(
            rule_row, rule_map, self.edits.get(row.key) or {},
            self.fields_provider() if self.fields_provider else {},
            self.labels_provider(), options, self.lookups,
            self.pending_ops.setdefault(row.key, set()), self._locked, existing_name, note, conflicts,
            rule_sources=rule_res.applied)
        editor.edited.connect(lambda changes, r=row: self._on_edited(r, changes))
        editor.rebuild_requested.connect(lambda: QTimer.singleShot(0, self._rerender_detail))
        self.detail.show_row(row, status, existing, mapping, self.labels_provider(),
                             attach, self.odoo_url, options, editor=editor)
        self.detail.title.setText((code or row.part_number or "(no part number)")
                                  + (EDITED_MARK if self.edits.get(row.key) else ""))
        if self._locked:
            self.detail.attach.setEnabled(False)

    def refresh_detail(self):
        self.refresh_effective()
        self._on_selection()

    # ------------------------------------------------------------------
    # CAD attachment checkboxes
    # ------------------------------------------------------------------
    def _on_item_changed(self, item: QTreeWidgetItem, column: int):
        if column != COL_CAD or self._syncing:
            return
        row: ReviewRow = item.data(0, ROW_ROLE)
        self._set_attach(row.key, item.checkState(COL_CAD))

    def _on_detail_attach(self, row: ReviewRow, checked: bool):
        self._set_attach(row.key, Qt.Checked if checked else Qt.Unchecked)

    def _set_attach(self, key, state):
        self._syncing = True
        for it in self._items_by_key.get(key, []):
            it.setCheckState(COL_CAD, state)
        self._syncing = False
        items = self.tree.selectedItems()
        if items and items[0].data(0, ROW_ROLE).key == key:
            self.detail._silent = True
            self.detail.attach.setChecked(state == Qt.Checked)
            self.detail._silent = False
        self.attach_changed.emit()

    def set_all_attach(self, checked: bool):
        self._syncing = True
        state = Qt.Checked if checked else Qt.Unchecked
        for it in self._iter_items():
            it.setCheckState(COL_CAD, state)
        self._syncing = False
        self.refresh_detail()
        self.attach_changed.emit()

    def attachment_keys(self) -> Set[tuple]:
        return {key for key, items in self._items_by_key.items()
                if any(i.checkState(COL_CAD) == Qt.Checked for i in items)}

    def attached_rows(self) -> List[ReviewRow]:
        keys = self.attachment_keys()
        return [r for r in unique_rows(self.root) if r.key in keys]

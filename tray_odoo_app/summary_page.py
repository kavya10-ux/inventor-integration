"""Step 5 - "Push to Odoo": what will happen, before anything is written."""
from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .review_model import OdooStatus, ReviewRow, bom_preview, effective_name, unique_rows
from .theme import C
from .ui_widgets import CHIP_ROLE, Banner, StatTile, TreeDelegate, card, label, make_icon


class SummaryPage(QWidget):
    save_mapping_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 14)
        outer.setSpacing(16)

        main = QVBoxLayout()
        main.setSpacing(14)
        outer.addLayout(main, 1)

        main.addWidget(label("STEP 5 OF 5", "section"))
        self.title = label("Ready to push to Odoo", "h1")
        main.addWidget(self.title)
        main.addWidget(label("Nothing has been written yet. Review the summary, then push.", "muted"))

        tiles = QGridLayout()
        tiles.setHorizontalSpacing(12)
        self.t_new = StatTile("New products", "0", C.GREEN)
        self.t_upd = StatTile("Products updated", "0", C.BLUE)
        self.t_bom = StatTile("Bills of Materials", "0", C.INK)
        self.t_cad = StatTile("CAD attachments", "0", C.INK)
        self.t_iss = StatTile("Parts with issues", "0", C.AMBER)
        for i, t in enumerate((self.t_new, self.t_upd, self.t_bom, self.t_cad, self.t_iss)):
            tiles.addWidget(t, 0, i)
        main.addLayout(tiles)

        box = card()
        b = QVBoxLayout(box)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(0)
        tabs = QHBoxLayout()
        tabs.setContentsMargins(14, 10, 14, 6)
        tabs.setSpacing(6)
        self.tab_group = QButtonGroup(self)
        self.tab_buttons: List[QPushButton] = []
        for i, name in enumerate(["All", "New", "Update", "BoMs", "CAD files"]):
            btn = QPushButton(name)
            btn.setProperty("chip", True)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            if i == 0:
                btn.setChecked(True)
            self.tab_group.addButton(btn, i)
            self.tab_buttons.append(btn)
            tabs.addWidget(btn)
        tabs.addStretch(1)
        self.tab_group.idClicked.connect(lambda _: self._apply_tab())
        b.addLayout(tabs)

        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["RECORD", "ACTION", "DETAILS"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setItemDelegate(TreeDelegate(self.table))
        self.table.setStyleSheet("QTableWidget { border: none; border-top: 1px solid %s; border-radius: 0; }" % C.LINE)
        hdr = self.table.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 110)
        b.addWidget(self.table, 1)
        main.addWidget(box, 1)

        # Side: what happens
        side_card = card()
        side_card.setFixedWidth(330)
        s = QVBoxLayout(side_card)
        s.setContentsMargins(18, 16, 18, 16)
        s.setSpacing(10)
        s.addWidget(label("WHAT HAPPENS", "section"))
        self.facts = QVBoxLayout()
        self.facts.setSpacing(10)
        s.addLayout(self.facts)
        s.addSpacing(4)
        self.mapping_banner = Banner()
        s.addWidget(self.mapping_banner)
        self.issue_banner = Banner()
        s.addWidget(self.issue_banner)
        self.odoo_banner = Banner()
        s.addWidget(self.odoo_banner)
        s.addStretch(1)
        side = QVBoxLayout()
        side.addWidget(side_card, 1)
        outer.addLayout(side)

        self._rows: List[tuple] = []  # (tab ids, record, action chip, details)

    def _fact(self, text: str, sub: str = ""):
        row = QHBoxLayout()
        row.setSpacing(10)
        ic = label()
        ic.setPixmap(make_icon("check", C.GREEN, 16).pixmap(16, 16))
        row.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        t = label(text, wrap=True)
        t.setStyleSheet("font-weight: 600;")
        col.addWidget(t)
        if sub:
            col.addWidget(label(sub, "small", wrap=True))
        row.addLayout(col, 1)
        w = QWidget()
        w.setLayout(row)
        self.facts.addWidget(w)

    def refresh(self, root: ReviewRow, status: OdooStatus, mapping: Dict[str, str],
                attached: List[ReviewRow], mapping_dirty: bool, assembly_name: str,
                options: Optional[dict] = None):
        options = options or {}
        units = options.get("units") or {}
        assembly_material = options.get("assembly_material", "ignore")
        rows = unique_rows(root)
        by_code: Dict[str, ReviewRow] = {}
        for r in rows:
            by_code.setdefault(r.part_number, r)
        assemblies = [r for r in rows if r.is_assembly]
        new = [c for c in by_code if status.base_status(c) == "new"]
        upd = [c for c in by_code if status.base_status(c) == "update"]
        issues = [r for r in rows if r.warnings]
        attached_keys = {r.key for r in attached}

        self.title.setText(f"Ready to push {assembly_name} to Odoo")
        if status.ok:
            self.t_new.set(len(new))
            self.t_upd.set(len(upd))
        else:
            self.t_new.set("—", "Odoo not checked")
            self.t_upd.set("—", f"{len(by_code)} products total")
        n_mat_boms = sum(1 for r in rows if not r.children
                         and bom_preview(r, mapping, units, assembly_material)[0])
        self.t_bom.set(len(assemblies) + n_mat_boms,
                       (f"incl. {n_mat_boms} raw-material BoM{'s' if n_mat_boms != 1 else ''}" if n_mat_boms else
                        "incl. top-level assembly") if assemblies or n_mat_boms else "single part - no BoM")
        self.t_cad.set(len(attached_keys), "tick “CAD” on the parts page" if not attached_keys else "")
        self.t_iss.set(len(issues), "pushed as they are" if issues else "")

        self._rows = []
        for code, r in by_code.items():
            st = status.base_status(code)
            record = f"[{code}]  {effective_name(r, mapping)}"
            if st == "update":
                current = (status.existing.get(code) or {}).get("name", "")
                new_name = effective_name(r, mapping)
                detail = f"Name: {current} → {new_name}" if current and current != new_name else "Values refreshed from CAD"
                self._rows.append(({0, 2}, record, ("Update", "update"), detail))
            elif st == "new":
                bits = [r.material or "no material"]
                if r.key in attached_keys:
                    bits.append("CAD attached")
                self._rows.append(({0, 1}, record, ("Create", "new"), " · ".join(bits)))
            else:
                self._rows.append(({0}, record, ("Create / update", "unknown"), "Odoo status not checked"))
        n_boms = 0
        for r in rows:
            lines, _note = bom_preview(r, mapping, units, assembly_material)
            if not lines:
                continue
            n_boms += 1
            chip = ("Replace" if status.base_status(r.part_number) == "update" else "Create",
                    "assembly" if r.is_assembly else "part")
            mat = [v for k, v, _t in lines if k == "Raw material"]
            n = len(lines) - len(mat)
            bits = [f"{n} component line{'s' if n != 1 else ''}"] if n else []
            bits += [f"raw material: {m}" for m in mat]
            self._rows.append(({0, 3}, f"[BoM]  {r.part_number}", chip, " · ".join(bits)))
        for r in attached:
            self._rows.append(({0, 4}, f"[{r.part_number}]  {r.filename}", ("Attach", "brand"), "Inventor file uploaded"))

        counts = [len(self._rows), len(new), len(upd), n_boms, len(attached_keys)]
        for btn, name, n in zip(self.tab_buttons, ["All", "New", "Update", "BoMs", "CAD files"], counts):
            btn.setText(f"{name} ({n})")
        self._apply_tab()

        # facts
        while self.facts.count():
            w = self.facts.takeAt(0).widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        n_prod = len(by_code)
        self._fact(f"{n_prod} product{'s' if n_prod != 1 else ''} created or updated",
                   "Matched on Internal Reference (Part No).")
        if n_mat_boms:
            self._fact(f"{n_mat_boms} raw-material BoM{'s' if n_mat_boms != 1 else ''} for parts",
                       "Unit from the Quantity mapping row (None = the material's own unit). "
                       "See the BoMs tab for each line.")
        if assemblies:
            self._fact(f"{len(assemblies)} Bills of Materials built",
                       "Earlier BoMs created by this connector are replaced, nested for sub-assemblies.")
        else:
            self._fact("Single part - no Bill of Materials", "Only the product is created or updated.")
        self._fact("Thumbnails used as product images", "When Inventor provides a preview image.")
        if attached_keys:
            self._fact(f"{len(attached_keys)} CAD files attached", "Uploaded to the product and its BoM.")
        mapped = len(mapping)
        self._fact(f"{mapped} mapped field{'s' if mapped != 1 else ''} applied" if mapped else "No custom field mapping",
                   "From the saved field mapping.")

        if mapping_dirty:
            self.mapping_banner.show_message(
                "warn", "Mapping has unsaved changes",
                "The push uses the last saved mapping.", "Save now",
                self.save_mapping_requested.emit)
        else:
            self.mapping_banner.clear()
        if issues:
            self.issue_banner.show_message(
                "warn", f"{len(issues)} parts have issues",
                "They are pushed as they are. Review them on the parts page if unsure.")
        else:
            self.issue_banner.clear()
        if not status.ok:
            self.odoo_banner.show_message("info", "Odoo status not checked", status.error or "")
        else:
            self.odoo_banner.clear()

    def _apply_tab(self):
        tab = self.tab_group.checkedId()
        visible = [r for r in self._rows if tab in r[0]]
        self.table.setRowCount(len(visible))
        for i, (_tabs, record, chip, detail) in enumerate(visible):
            a = QTableWidgetItem(record)
            a.setToolTip(record)
            self.table.setItem(i, 0, a)
            c = QTableWidgetItem()
            c.setData(CHIP_ROLE, chip)
            self.table.setItem(i, 1, c)
            d = QTableWidgetItem(detail)
            d.setForeground(Qt.darkGray)
            d.setToolTip(detail)
            self.table.setItem(i, 2, d)

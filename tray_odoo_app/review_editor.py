"""Editable "what will be sent to Odoo" panel for the Review parts screen.

For the selected part / assembly it shows every value the push will write -
product fields, the raw-material BoM line, the BoM operations and (read
only) the components - and lets the user change them for THIS part only.

Edits are reported as ``{odoo_field_path: value}`` (``None`` = back to the
Inventor value) through ``PartEditor.edited``; the parts page keeps them
per part and hands them to the push (see mapping_rules.apply_review_edits).
The Inventor files are never changed.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .logger import get_logger
from .mapping_rules import MAX_OPERATIONS, OPERATION_PREFIX, QTY_PATH, UOM_PATH, is_blocked, material_code_suffix
from .property_labels import english_label
from .review_model import (
    ReviewRow,
    edited_view,
    effective_code,
    effective_name,
    operations_preview,
    raw_material_preview,
)
from .theme import C
from .ui_widgets import button, hline, label, make_icon

log = get_logger()

COMPONENT_PATH = "bom_material.product_id"
FIELD_ROLE = "review_field"


def op_path(slot: int, sub: str) -> str:
    return f"{OPERATION_PREFIX}{slot}.{sub}"


class OdooLookups:
    """Lists from the connected Odoo for the review dropdowns (work centers,
    categories, raw materials, units). Loaded on first use and cached for
    the life of the review window; a failed load is remembered (empty list
    + ``errors[kind]``) so an offline Odoo doesn't stall every click."""

    def __init__(self, loaders: Dict[str, Callable[[], list]], uoms: Optional[list] = None):
        self._loaders = dict(loaders or {})
        self._cache: Dict[str, list] = {}
        self.errors: Dict[str, str] = {}
        if uoms is not None:
            self._cache["uoms"] = list(uoms)

    def get(self, kind: str) -> list:
        if kind in self._cache:
            return self._cache[kind]
        items: list = []
        loader = self._loaders.get(kind)
        if loader is not None:
            try:
                items = list(loader() or [])
            except Exception as exc:
                self.errors[kind] = str(exc)
                log.warning("review: could not load %s from Odoo: %s", kind, exc)
        self._cache[kind] = items
        return items

    def reload(self, kind: Optional[str] = None):
        for k in ([kind] if kind else list(self._cache)):
            if k != "uoms" or k in self._loaders:
                self._cache.pop(k, None)
                self.errors.pop(k, None)


class PartEditor(QWidget):
    """Sections for one row. Rebuilt by the parts page after every change."""

    edited = Signal(object)            # {field_path: value or None}
    rebuild_requested = Signal()       # e.g. "+ Add operation"

    def __init__(self, row: ReviewRow, mapping: Dict[str, str], edits: Dict[str, str],
                 field_meta: Dict[str, dict], labels: Dict[str, str], options: dict,
                 lookups: Optional[OdooLookups], pending_ops: Set[int], locked: bool = False,
                 existing_name: str = "", status_note: str = "",
                 code_conflicts: Optional[List[str]] = None, parent=None,
                 rule_sources: Optional[Dict[str, str]] = None):
        super().__init__(parent)
        self.row = row
        # {odoo field: rule name} for values set by the Rules tab.
        self.rule_sources = dict(rule_sources or {})
        self.base_mapping = dict(mapping or {})
        self.edits = dict(edits or {})
        self.field_meta = field_meta or {}
        self.labels = labels or {}
        self.options = options or {}
        self.lookups = lookups
        self.pending_ops = pending_ops
        self.code_conflicts = list(code_conflicts or [])
        self._current: Dict[str, str] = {}
        self._widgets: Dict[str, QWidget] = {}
        self.view, self.vmap = edited_view(row, self.base_mapping, self.edits)

        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(self._product_section(existing_name, status_note))
        if not row.children or self.options.get("assembly_material") == "add":
            lay.addWidget(self._material_section())
        lay.addWidget(self._operations_section())
        if row.children:
            lay.addWidget(self._components_section())
        self.setEnabled(not locked)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _section(self, title: str, hint: str = "") -> Tuple[QWidget, QVBoxLayout]:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(hline())
        head = QHBoxLayout()
        head.addWidget(label(title.upper(), "section"))
        head.addStretch(1)
        lay.addLayout(head)
        if hint:
            lay.addWidget(label(hint, "small", wrap=True))
        return box, lay

    def _prop_for(self, mapping: Dict[str, str], fld: str) -> str:
        return next((p for p, f in mapping.items() if f == fld), "")

    def _sw_value(self, fld: str) -> str:
        """The value WITHOUT review edits (what Inventor gives)."""
        if fld == "name":
            return effective_name(self.row, self.base_mapping)
        if fld == "default_code":
            return effective_code(self.row, self.base_mapping)
        prop = self._prop_for(self.base_mapping, fld)
        return (self.row.props.get(prop) or "").strip() if prop else ""

    def _value(self, fld: str) -> str:
        """The value the push will send (edits applied)."""
        if fld == "name":
            return effective_name(self.view, self.vmap)
        if fld == "default_code":
            return effective_code(self.view, self.vmap)
        prop = self._prop_for(self.vmap, fld)
        return (self.view.props.get(prop) or "").strip() if prop else ""

    def _source_text(self, fld: str) -> Tuple[str, bool]:
        if fld in self.edits:
            was = self._sw_value(fld)
            origin = "rule value" if fld in self.rule_sources else "Inventor value"
            return (f"Edited here · {origin}: {was}" if was else f"Edited here · empty {'from rule' if fld in self.rule_sources else 'in Inventor'}"), True
        if fld in self.rule_sources:
            if fld == UOM_PATH:
                return (f"From rule “{self.rule_sources[fld]}” - used if the raw material is created; "
                        "an existing material keeps its own unit"), False
            return f"From rule “{self.rule_sources[fld]}”", False
        prop = self._prop_for(self.base_mapping, fld)
        if prop and (self.row.props.get(prop) or "").strip():
            return f"From Inventor: {english_label(prop)}", False
        if fld == "name" and not prop:
            return "Default: Description (or Part No)", False
        if fld == "default_code" and not prop:
            return "Default: Part No (or file name)", False
        if prop:
            return f"Empty in Inventor ({english_label(prop)})", False
        return "Not mapped - type a value to send one for this part", False

    def _commit(self, fld: str, value) -> None:
        value = "" if value is None else str(value).strip()
        if value == self._current.get(fld, ""):
            return
        self.edited.emit({fld: value})

    def _reset(self, fields: List[str]) -> None:
        self.edited.emit({f: None for f in fields})

    def _reset_button(self, fields: List[str]) -> QPushButton:
        btn = button("Reset", variant="link", size="sm", icon=make_icon("refresh", C.BRAND))
        btn.setToolTip("Back to the Inventor value")
        btn.clicked.connect(lambda: self._reset(fields))
        return btn

    def _line_edit(self, fld: str, value: str, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(value)
        edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        edit.setMinimumWidth(40)
        edit.setPlaceholderText(placeholder)
        edit.setProperty(FIELD_ROLE, fld)
        edit.editingFinished.connect(lambda e=edit, f=fld: self._commit(f, e.text()))
        self._widgets[fld] = edit
        return edit

    def _combo(self, fld: str, items: List[Tuple[str, str]], value: str, editable: bool,
               placeholder: str = "", missing_note: str = "(not in Odoo)") -> QComboBox:
        """``items`` = [(display, value)]. The current value is selected; one
        that is not in the list is shown as "<value> (not in Odoo)"."""
        combo = QComboBox()
        combo.setProperty(FIELD_ROLE, fld)
        combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        combo.setMinimumWidth(60)
        # Long names (raw materials) must not widen the panel: the closed
        # box elides, the open list is as wide as it needs.
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        combo.view().setTextElideMode(Qt.ElideNone)
        combo.setMaxVisibleItems(20)
        values = [v for _d, v in items]
        if editable:
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.NoInsert)
        if value and value not in values and value.lower() not in [v.lower() for v in values]:
            combo.addItem(f"{value} {missing_note}", value)
        elif not value:
            combo.addItem("" if editable else (placeholder or ""), "")
        for display, v in items:
            combo.addItem(display, v)
        idx = next((i for i in range(combo.count())
                    if (combo.itemData(i) or "").lower() == (value or "").lower()), 0)
        combo.setCurrentIndex(idx)
        if editable:
            comp = QCompleter([combo.itemText(i) for i in range(combo.count())], combo)
            comp.setCaseSensitivity(Qt.CaseInsensitive)
            comp.setFilterMode(Qt.MatchContains)
            combo.setCompleter(comp)
            if placeholder:
                combo.lineEdit().setPlaceholderText(placeholder)

            def finish(c=combo, f=fld):
                text = c.currentText().strip()
                match = next((i for i in range(c.count()) if c.itemText(i) == text), -1)
                self._commit(f, c.itemData(match) if match >= 0 else text)

            combo.lineEdit().setCursorPosition(0)   # show the start ("[code] …")
            combo.lineEdit().editingFinished.connect(finish)
            combo.activated.connect(lambda _i, fn=finish: fn())
        else:
            combo.activated.connect(lambda i, c=combo, f=fld: self._commit(f, c.itemData(i)))
        self._widgets[fld] = combo
        return combo

    def _field_block(self, title: str, widget: QWidget, fields: List[str], source: str,
                     edited: bool, problem: str = "") -> QWidget:
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(6)
        t = label(title, "muted")
        top.addWidget(t)
        top.addStretch(1)
        if edited:
            top.addWidget(self._reset_button(fields))
        v.addLayout(top)
        v.addWidget(widget)
        src = label(source, "small", wrap=True)
        if problem:
            src.setText(problem)
            src.setStyleSheet(f"color: {C.RED}; font-size: 8.5pt;")
        elif edited:
            src.setStyleSheet(f"color: {C.BRAND}; font-size: 8.5pt; font-weight: 600;")
        v.addWidget(src)
        if edited:
            widget.setStyleSheet(f"border: 1px solid {C.BRAND};")
        return box

    def focus_field(self, fld: str) -> bool:
        w = self._widgets.get(fld)
        if w is None:
            return False
        w.setFocus(Qt.OtherFocusReason)
        return True

    # ------------------------------------------------------------------
    # Product fields
    # ------------------------------------------------------------------
    def _product_fields(self) -> List[str]:
        out = ["name", "default_code"]
        for fld in list(self.base_mapping.values()) + list(self.edits):
            if (not fld or fld in out or is_blocked(fld)
                    or fld.startswith("bom_material.") or fld.startswith(OPERATION_PREFIX)):
                continue
            out.append(fld)
        return out

    def _product_widget(self, fld: str, value: str) -> QWidget:
        meta = self.field_meta.get(fld) or {}
        ftype = meta.get("type")
        if fld == "categ_id":
            cats = self.lookups.get("categories") if self.lookups else []
            return self._combo(fld, [(c["name"], c["name"]) for c in cats], value, editable=True,
                               placeholder="Choose a category")
        if ftype == "boolean":
            return self._combo(fld, [("Yes", "Yes"), ("No", "No")], value, editable=False)
        if ftype == "selection" and meta.get("selection"):
            items = [(str(lbl), str(lbl)) for _k, lbl in meta["selection"]]
            return self._combo(fld, items, value, editable=False)
        return self._line_edit(fld, value)

    def _product_section(self, existing_name: str, status_note: str) -> QWidget:
        box, lay = self._section("Sent to Odoo · Product",
                                 status_note or "Change any value for this part only - the Inventor file "
                                                "is not changed.")
        if existing_name and existing_name != self._value("name"):
            lay.addWidget(label(f"Current name in Odoo: {existing_name} - will be replaced", "small", wrap=True))
        for fld in self._product_fields():
            value = self._value(fld)
            self._current[fld] = value
            title = self.labels.get(fld) or {"name": "Product name",
                                             "default_code": "Internal Reference"}.get(fld, fld)
            source, edited = self._source_text(fld)
            problem = ""
            if fld == "default_code" and self.code_conflicts:
                problem = (f"Same Internal Reference as {', '.join(self.code_conflicts[:3])} - they will be "
                           "pushed as ONE Odoo product.")
            lay.addWidget(self._field_block(title, self._product_widget(fld, value), [fld], source, edited,
                                            problem))
        return box

    # ------------------------------------------------------------------
    # Raw material (BoM component of this part)
    # ------------------------------------------------------------------
    def _material_section(self) -> QWidget:
        box, lay = self._section("Bill of Materials · Raw material")
        units = self.options.get("units") or {}
        mat = raw_material_preview(self.view, self.vmap, units)
        comp = mat["name"] if mat else ""
        qty_prop = self._prop_for(self.vmap, QTY_PATH)
        qty = (mat or {}).get("qty_text") or ((self.view.props.get(qty_prop) or "").strip() if qty_prop else "")
        uom_prop = self._prop_for(self.vmap, UOM_PATH)
        uom = (self.view.props.get(uom_prop) or "").strip() if uom_prop else ""
        self._current.update({COMPONENT_PATH: comp, QTY_PATH: qty, UOM_PATH: uom})

        mats = self.lookups.get("materials") if self.lookups else []
        items = [((f"[{m['code']}] {m['name']}" if m["code"] else m["name"]), (m["code"] or m["name"]))
                 for m in mats]
        # Inventor material "… - 1029002": the push matches it on the code
        # after the last " - ", so show that Odoo product (not "not in Odoo").
        code = material_code_suffix(comp)
        if comp and code and comp.lower() not in [v.lower() for _d, v in items] \
                and code.lower() in [v.lower() for _d, v in items]:
            comp = code
            self._current[COMPONENT_PATH] = comp
        source, edited = self._source_text(COMPONENT_PATH)
        lay.addWidget(self._field_block(
            "Component", self._combo(COMPONENT_PATH, items, comp, editable=True,
                                     placeholder="No raw material - type or pick one"),
            [COMPONENT_PATH], source, edited))

        row = QHBoxLayout()
        row.setSpacing(8)
        source, edited_q = self._source_text(QTY_PATH)
        problem = (mat or {}).get("problem", "") if comp else ""
        row.addWidget(self._field_block("Quantity", self._line_edit(QTY_PATH, qty, "e.g. 0.91"),
                                        [QTY_PATH], source, edited_q, problem), 1)
        uom_items = [(u["name"], u["name"]) for u in (self.lookups.get("uoms") if self.lookups else [])]
        source, edited_u = self._source_text(UOM_PATH)
        if not uom and not edited_u:
            source = (mat or {}).get("unit_source") or "Material's own unit"
        row.addWidget(self._field_block("Unit", self._combo(UOM_PATH, uom_items, uom, editable=False,
                                                            placeholder="(material's own unit)"),
                                        [UOM_PATH], source, edited_u), 1)
        lay.addLayout(row)
        if not comp:
            lay.addWidget(label("No raw-material line will be added for this part.", "small", wrap=True))
        return box

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------
    def _operations_section(self) -> QWidget:
        box, lay = self._section("Bill of Materials · Operations")
        ops = {op["slot"]: op for op in operations_preview(self.view, self.vmap)}
        self.pending_ops.difference_update(ops)
        slots = sorted(set(ops) | set(self.pending_ops))
        wcs = self.lookups.get("workcenters") if self.lookups else []
        wc_items = [((f"{w['name']} ({w['code']})" if w.get("code") else w["name"]), w["name"]) for w in wcs]
        if self.lookups is not None and self.lookups.errors.get("workcenters"):
            lay.addWidget(label("Could not load work centers from Odoo - type the name.", "small", wrap=True))
        for slot in slots:
            op = ops.get(slot) or {"slot": slot, "sequence": slot * 10, "workcenter": "", "name": "",
                                   "minutes": 0.0, "problem": ""}
            lay.addWidget(self._operation_row(op, wc_items))
        if not slots:
            lay.addWidget(label("No operations for this part.", "small", wrap=True))
        used = set(slots)
        free = [n for n in range(1, MAX_OPERATIONS + 1) if n not in used]
        add = button("Add operation", variant="link", size="sm", icon=make_icon("sparkle", C.BRAND))
        add.setEnabled(bool(free))
        add.setToolTip("Add an operation to this part's BoM" if free
                       else f"All {MAX_OPERATIONS} operation slots are used")
        add.clicked.connect(lambda: self._add_operation(free))
        lay.addWidget(add, 0, Qt.AlignLeft)
        return box

    def _operation_row(self, op: dict, wc_items: List[Tuple[str, str]]) -> QWidget:
        slot = op["slot"]
        wc_f, time_f, name_f = (op_path(slot, "workcenter_id"), op_path(slot, "time_cycle_manual"),
                                op_path(slot, "name"))
        fields = [wc_f, time_f, name_f]
        edited = any(f in self.edits for f in fields)
        minutes = "" if op.get("minutes") is None else f"{op['minutes']:g}"
        self._current.update({wc_f: op.get("workcenter") or "", time_f: minutes})

        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(f"Operation {op['sequence']}", "muted"))
        top.addStretch(1)
        if edited:
            top.addWidget(self._reset_button(fields))
        remove = QPushButton()
        remove.setIcon(make_icon("close", C.MUTED))
        remove.setFlat(True)
        remove.setCursor(Qt.PointingHandCursor)
        remove.setToolTip("Remove this operation for this part")
        remove.setFixedSize(24, 24)
        remove.clicked.connect(lambda: self._remove_operation(slot, fields))
        top.addWidget(remove)
        v.addLayout(top)

        line = QHBoxLayout()
        line.setSpacing(6)
        combo = self._combo(wc_f, wc_items, op.get("workcenter") or "", editable=True,
                            placeholder="Choose a work center")
        line.addWidget(combo, 1)
        mins = self._line_edit(time_f, minutes, "min")
        mins.setFixedWidth(64)
        mins.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        line.addWidget(mins)
        line.addWidget(label("min", "muted"))
        v.addLayout(line)

        if op.get("problem"):
            note = label(op["problem"], "small", wrap=True)
            note.setStyleSheet(f"color: {C.AMBER}; font-size: 8.5pt;")
        elif not op.get("workcenter"):
            note = label("New operation - choose a work center to add it.", "small", wrap=True)
        elif edited:
            note = label("Edited here", "small")
            note.setStyleSheet(f"color: {C.BRAND}; font-size: 8.5pt; font-weight: 600;")
        else:
            name = op.get("name") if op.get("name") != op.get("workcenter") else ""
            note = label(("From Inventor" + (f" · name: {name}" if name else "")), "small")
        v.addWidget(note)
        if edited:
            combo.setStyleSheet(f"border: 1px solid {C.BRAND};")
        return box

    def _add_operation(self, free: List[int]):
        for n in free:
            if n not in self.pending_ops:
                self.pending_ops.add(n)
                break
        self.rebuild_requested.emit()

    def _remove_operation(self, slot: int, fields: List[str]):
        if slot in self.pending_ops and not self._current.get(fields[0]):
            self.pending_ops.discard(slot)
            self.rebuild_requested.emit()
            return
        self.pending_ops.discard(slot)
        self.edited.emit({f: "" for f in fields})

    # ------------------------------------------------------------------
    # Components (read only - they come from the CAD structure)
    # ------------------------------------------------------------------
    def _components_section(self) -> QWidget:
        box, lay = self._section("Bill of Materials · Components",
                                 "From the Inventor assembly - change the structure in Inventor.")
        for child in self.row.children:
            line = QHBoxLayout()
            name = label(f"[{child.part_number or '?'}]  {child.description or child.filename}", wrap=True)
            line.addWidget(name, 1)
            line.addWidget(label(f"{child.qty:g} Units", "muted"))
            lay.addLayout(line)
        return box

"""Pure-Python view model for the assembly review screens.

No Qt in here - just the data the pages render:

* ``ReviewRow`` - one display row of the parts tree. Sibling instances of
  the same file/configuration are merged into one row with a summed Qty
  (display only; the push still uses the untouched assembly).
* issue grouping for the warnings panel,
* Odoo status lookup (New / Update) for every unique part number,
* CAD property statistics + type inference + mapping suggestions for the
  field-mapping page.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from .mapping_rules import (MAX_OPERATIONS, OPERATION_PREFIX, QTY_PATH, RELATIONAL, UOM_PATH, bom_line_unit,
                            ConversionError, apply_review_edits, is_blocked, kind_fits, parse_number)
from .models import AssemblyDocument, ComponentNode
from .rules_engine import RuleResult, apply_rules

NodeKey = Tuple[str, str]


def node_key(path: str, configuration: str) -> NodeKey:
    # Same key odoo_sync_service._node_key uses.
    return ((path or "").strip().lower(), (configuration or "").strip().lower())


# ── Rows ────────────────────────────────────────────────────────────────
@dataclass
class ReviewRow:
    key: NodeKey
    part_number: str
    description: str
    is_assembly: bool
    qty: float
    revision: str
    material: str
    filename: str
    path: str
    configuration: str
    warnings: List[str]
    props: Dict[str, str]
    node: Optional[ComponentNode] = None
    is_root: bool = False
    # Warnings from the Inventor scan itself (unreadable, no properties...).
    # ``warnings`` = these + the configuration checks, recomputed by the
    # Review screen whenever the mapping or a review edit changes.
    scan_warnings: List[str] = field(default_factory=list)
    extra: Dict[str, str] = field(default_factory=dict)
    children: List["ReviewRow"] = field(default_factory=list)

    @property
    def ext(self) -> str:
        return os.path.splitext(self.filename or self.path or "")[1].lower()


def _row_from_node(node: ComponentNode) -> ReviewRow:
    return ReviewRow(
        key=node_key(node.path, node.configuration),
        part_number=node.part_number,
        description=node.description,
        is_assembly=node.is_assembly,
        qty=float(node.qty or 1.0),
        revision=node.revision,
        material=node.material,
        filename=node.filename,
        path=node.path,
        configuration=node.configuration,
        warnings=list(node.warnings),
        scan_warnings=list(node.warnings),
        props=dict(node.raw_props or {}),
        node=node,
        extra={
            "Vendor": node.vendor,
            "Cost": node.cost,
            "Unit of measure": node.uom,
            "Status": node.status,
            "Project": node.project,
            "Date completed": node.date_completed,
        },
    )


def merge_siblings(nodes: Iterable[ComponentNode]) -> List[ReviewRow]:
    groups: "OrderedDict[NodeKey, ReviewRow]" = OrderedDict()
    for node in nodes:
        key = node_key(node.path, node.configuration)
        if key in groups and key != ("", ""):
            groups[key].qty += float(node.qty or 1.0)
            continue
        row = _row_from_node(node)
        row.children = merge_siblings(node.children)
        groups[key if key != ("", "") else (f"__{id(node)}", "")] = row
    return list(groups.values())


def build_rows(assembly: AssemblyDocument) -> ReviewRow:
    root = ReviewRow(
        key=node_key(assembly.full_path, assembly.configuration),
        part_number=assembly.part_number,
        description=assembly.description,
        is_assembly=not getattr(assembly, "is_part", False),
        qty=1.0,
        revision=(assembly.properties or {}).get("Revision Number", ""),
        material=(assembly.properties or {}).get("Material", "") if getattr(assembly, "is_part", False) else "",
        filename=assembly.filename,
        path=assembly.full_path,
        configuration=assembly.configuration,
        warnings=list(getattr(assembly, "warnings", []) or []),
        scan_warnings=list(getattr(assembly, "warnings", []) or []),
        props=dict(assembly.properties or {}),
        node=None,
        is_root=True,
    )
    root.children = merge_siblings(assembly.children)
    # Shared Internal References are flagged by the Review screen from the
    # values that will really be sent (see config_warnings / parts_page).
    return root


def _flag_shared_part_numbers(root: "ReviewRow") -> None:
    """Different files/configurations with the same Part No become ONE
    Odoo product (matched on Internal Reference): the last one pushed
    overwrites the others and the BoMs point at the same product."""
    by_code: Dict[str, List[ReviewRow]] = {}
    seen = set()
    for row in walk(root):
        if row.key in seen or not row.part_number:
            continue
        seen.add(row.key)
        by_code.setdefault(row.part_number, []).append(row)
    for code, rows in by_code.items():
        if len(rows) < 2:
            continue
        msg = (f"Same Part No '{code}' on {len(rows)} different files/configurations - "
               "they will be pushed as one Odoo product.")
        for row in walk(root):
            if row.part_number == code and msg not in row.warnings:
                row.warnings.append(msg)


def walk(row: ReviewRow):
    yield row
    for child in row.children:
        yield from walk(child)


def unique_rows(root: ReviewRow) -> List[ReviewRow]:
    """One row per unique file/configuration (first occurrence wins)."""
    seen = set()
    out = []
    for row in walk(root):
        if row.key in seen:
            continue
        seen.add(row.key)
        out.append(row)
    return out


# ── Issues ──────────────────────────────────────────────────────────────
ISSUE_TEXT = {
    "reference": ("Reference from file name",
                  "No PartNo and nothing mapped to Internal Reference - file name used."),
    "name": ("Product name empty", "The property mapped to Name is empty - another value is used."),
    "rawmat": ("Raw material qty issue", "Component set but quantity missing or invalid - no raw-material line."),
    "operation": ("Operation incomplete", "An operation is missing its work center or duration."),
    "vendorline": ("Vendor line incomplete", "Vendor values set without the vendor - no vendor line."),
    "partno": ("Part No missing", "No PartNo property - the file name is used as the Odoo internal reference."),
    "material": ("Material not set", "These parts have no Material property."),
    "vendor": ("Vendor not set", "These parts have no Vendor property."),
    "noprops": ("No custom properties", "The file has no custom properties at all."),
    "nonnative": ("Non-native file", "Not a .ipt / .iam file - some data may be missing."),
    "sharedcode": ("Shared reference",
                   "Different files sent with one Internal Reference - they become a single Odoo product."),
}


def issue_code(warning: str) -> str:
    w = warning.lower()
    if w.startswith("same part no") or w.startswith("same internal reference"):
        return "sharedcode"
    if w.startswith("internal reference:"):
        return "reference"
    if w.startswith("name:"):
        return "name"
    if w.startswith("raw material:"):
        return "rawmat"
    if w.startswith("operation "):
        return "operation"
    if w.startswith("vendor:"):
        return "vendorline"
    if "partno" in w or "part no" in w:
        return "partno"
    if "material" in w:
        return "material"
    if "vendor" in w:
        return "vendor"
    if "no custom properties" in w:
        return "noprops"
    if "non-native" in w:
        return "nonnative"
    return "other:" + warning


@dataclass
class IssueGroup:
    code: str
    title: str
    description: str
    rows: List[ReviewRow]
    severity: str = "warn"  # warn | error


def group_issues(rows: Iterable[ReviewRow]) -> List[IssueGroup]:
    groups: "OrderedDict[str, IssueGroup]" = OrderedDict()
    for row in rows:
        for warning in row.warnings:
            code = issue_code(warning)
            if code not in groups:
                title, desc = ISSUE_TEXT.get(code, (warning, ""))
                sev = "error" if "needs review" in warning.lower() or "unreadable" in warning.lower() else "warn"
                groups[code] = IssueGroup(code, title, desc, [], sev)
            if row not in groups[code].rows:
                groups[code].rows.append(row)
    return sorted(groups.values(), key=lambda g: (g.severity != "error", -len(g.rows)))


# ── Odoo status ─────────────────────────────────────────────────────────
@dataclass
class OdooStatus:
    ok: bool = False          # lookup ran successfully
    error: str = ""
    existing: Dict[str, dict] = field(default_factory=dict)  # default_code -> row
    checked_at: str = ""       # HH:MM:SS of the last successful lookup
    # Session markers from pushes done in this window (part numbers).
    pushed: set = field(default_factory=set)
    failed: set = field(default_factory=set)

    def base_status(self, part_number: str) -> str:
        """What Odoo says right now: new / update / unknown."""
        if not self.ok:
            return "unknown"
        return "update" if part_number in self.existing else "new"

    def status_for(self, part_number: str) -> str:
        """For display: adds "synced" / "failed" for parts pushed from
        this window, on top of what Odoo says."""
        if part_number in self.failed:
            return "failed"
        if part_number in self.pushed:
            return "synced"
        return self.base_status(part_number)


def lookup_odoo_status(sync_service, odoo, part_numbers: List[str]) -> OdooStatus:
    codes = sorted({p for p in part_numbers if p})
    try:
        fetch = getattr(sync_service, "_prefetch_existing_templates", None)
        if fetch is not None:
            existing = fetch(odoo, codes)
        else:
            existing = {}
            rows = odoo.search_read(
                "product.template", [("default_code", "in", codes)], ["id", "name", "default_code"]
            )
            for r in rows:
                if r.get("default_code") and r["default_code"] not in existing:
                    existing[r["default_code"]] = r
        return OdooStatus(ok=True, existing=existing, checked_at=datetime.now().strftime("%H:%M:%S"))
    except Exception as exc:  # offline, access rights...
        return OdooStatus(ok=False, error=str(exc))


def effective_name(row: ReviewRow, mapping: Dict[str, str]) -> str:
    """Product name the push will write: mapped 'name' property wins,
    otherwise description, otherwise part number (see ensure_product)."""
    for prop, fld in mapping.items():
        if fld == "name":
            value = (row.props.get(prop) or "").strip()
            if value:
                return value
    return row.description or row.part_number


# ── Review edits (values changed on the Review parts screen) ────────────
def rules_view(row: ReviewRow, mapping: Dict[str, str],
               rules=None) -> Tuple[ReviewRow, Dict[str, str], RuleResult]:
    """(row, mapping, result) with the Rules tab's rules applied - a copy of
    the row; the original keeps the Inventor values. Same function the
    push uses (rules_engine.apply_rules)."""
    res = apply_rules(row.props, mapping, rules or [], is_assembly=bool(row.is_assembly))
    if not res.applied:
        return row, mapping, res
    return replace(row, props=res.props), res.mapping, res


def edited_view(row: ReviewRow, mapping: Dict[str, str],
                edits: Optional[Dict[str, str]], rules=None) -> Tuple[ReviewRow, Dict[str, str]]:
    """(row, mapping) as the push will see them: Rules applied first, then
    ``edits`` (values typed on the Review screen win). A copy of the row;
    the original keeps the Inventor values."""
    if rules:
        row, mapping, _res = rules_view(row, mapping, rules)
    if not edits:
        return row, mapping
    props, merged = apply_review_edits(row.props, mapping, edits)
    return replace(row, props=props), merged


def effective_code(row: ReviewRow, mapping: Dict[str, str]) -> str:
    """Internal Reference the push will write: mapped default_code property
    wins, otherwise the Part No (see odoo_sync_service._effective_code)."""
    for prop, fld in mapping.items():
        if fld == "default_code":
            value = (row.props.get(prop) or "").strip()
            if value:
                return value
    return row.part_number


def effective_material(row: ReviewRow, mapping: Dict[str, str]) -> str:
    mat = raw_material_preview(row, mapping)
    return mat["name"] if mat else (row.material or "")


def operations_summary(row: ReviewRow, mapping: Dict[str, str]) -> str:
    """Short text for the parts table, e.g. "Sierra 2m · Mecanizado 6m"."""
    bits = []
    for op in operations_preview(row, mapping):
        if op["workcenter"]:
            bits.append(f"{op['workcenter']} {op['minutes']:g}m")
    return " · ".join(bits)


# ── Configuration checks (warnings) ──────────────────────────────────────
# A warning only when the CONFIGURATION does not give a usable value: a
# mapped property that is empty, a raw-material line or operation that is
# half filled, nothing at all giving an Internal Reference. A field that is
# simply not mapped is not a problem - nothing is sent for it.
def config_warnings(row: ReviewRow, mapping: Dict[str, str], options: Optional[dict] = None) -> List[str]:
    """Warnings for ``row`` with ``mapping`` (pass the edited view/mapping
    from edited_view() so review edits can fix them)."""
    options = options or {}
    out: List[str] = []
    base = os.path.splitext(row.filename or os.path.basename(row.path or ""))[0]

    def mapped(fld: str) -> str:
        return next((p for p, f in mapping.items() if f == fld), "")

    def val(prop: str) -> str:
        return (row.props.get(prop) or "").strip() if prop else ""

    # Internal Reference (the key that finds the product in Odoo)
    ref_prop = mapped("default_code")
    if ref_prop and not val(ref_prop):
        out.append(f"Internal Reference: the mapped property “{ref_prop}” is empty - "
                   f"“{row.part_number}” (Part No / file name) is used.")
    elif not ref_prop and base and row.part_number == base and not val(PART_NO_PROP):
        out.append(f"Internal Reference: no PartNo property and nothing mapped to Internal Reference - "
                   f"the file name “{base}” is used.")

    # Product name
    name_prop = mapped("name")
    if name_prop and not val(name_prop):
        out.append(f"Name: the mapped property “{name_prop}” is empty - "
                   f"“{row.description or row.part_number}” is used.")
    elif not name_prop and base and (row.description or "") in ("", base):
        out.append("Name: no Description property and nothing mapped to Name - the file name is used.")

    # Raw material: only where a line can be built, and only when a real
    # component is set but its quantity is missing / not a number. A part
    # without a component (bought-in parts: "Material <not specified>") is
    # fine - it simply gets no raw-material line.
    if mapped(COMPONENT_PATH_RM) and (not row.children or options.get("assembly_material") == "add"):
        mat = raw_material_preview(row, mapping)
        if mat is not None and mat["problem"] and not is_placeholder_material(mat["name"]):
            out.append(f"Raw material: “{mat['name']}” - {mat['problem']}.")

    # Operations
    for op in operations_preview(row, mapping):
        if op["problem"]:
            what = op["workcenter"] or op["name"] or "?"
            out.append(f"Operation {op['sequence']} ({what}): {op['problem']}.")

    # Vendor lines: values without the vendor itself
    for parent, spec in RELATIONAL.items():
        if spec.get("kind") != "line":
            continue
        key_prop = mapped(f"{parent}.{spec['key']}")
        others = [p for p, f in mapping.items() if f.startswith(parent + ".") and p != key_prop and val(p)]
        if others and not (key_prop and val(key_prop)):
            out.append(f"Vendor: {', '.join(others)} set but the {spec.get('key_label', 'vendor').lower()} "
                       "is empty - no vendor line.")
    return out


COMPONENT_PATH_RM = "bom_material.product_id"
# The property the scan reads the Part No from (cad_reader.INV_CONFIG["prop_part_number"]).
PART_NO_PROP = "Part Number"
_PLACEHOLDER_MATERIAL = re.compile(r"^\s*(material\s*)?<[^>]*>\s*$", re.IGNORECASE)


def is_placeholder_material(text: str) -> bool:
    """A "no material" placeholder text: "Material <not specified>",
    "Material <sin especificar>", ..."""
    return bool(_PLACEHOLDER_MATERIAL.match(str(text or "")))


def odoo_values_preview(row: ReviewRow, mapping: Dict[str, str],
                        field_labels: Dict[str, str],
                        units: Optional[Dict[str, dict]] = None) -> List[Tuple[str, str, str]]:
    """[(odoo label, value, source)] the push will write for this row.
    ``units`` ({property: {"id","name"}}) adds the unit set on the mapping row."""
    units = units or {}
    out: "OrderedDict[str, Tuple[str, str, str]]" = OrderedDict()
    out["name"] = (field_labels.get("name", "Name"), row.description or row.part_number, "Description")
    out["default_code"] = (field_labels.get("default_code", "Internal Reference"), row.part_number, "Part No")
    cost = row.extra.get("Cost", "")
    if cost:
        out["standard_price"] = (field_labels.get("standard_price", "Cost"), cost, "Cost")
    for prop, fld in mapping.items():
        value = (row.props.get(prop) or "").strip()
        if not fld or not value or is_blocked(fld):
            continue
        unit = (units.get(prop) or {}).get("name") or ""
        if fld == "bom_material.product_id":
            unit = ""                       # the unit shows on the Quantity line
        if fld == QTY_PATH:
            unit = (bom_line_unit(mapping, units) or {}).get("name") or ""
            uom_value = next(((row.props.get(p) or "").strip() for p, f in mapping.items()
                              if f == UOM_PATH and (row.props.get(p) or "").strip()), "")
            unit = uom_value or unit
        out[fld] = (field_labels.get(fld, fld), f"{value} {unit}" if unit else value, prop)
    return list(out.values())


def raw_material_preview(row: ReviewRow, mapping: Dict[str, str],
                         units: Optional[Dict[str, dict]] = None) -> Optional[dict]:
    """The raw-material BoM line the push would build for ``row`` (same
    rules as odoo_sync_service._material_line), or None without a material.
    Keys: name, qty (float|None), qty_text, unit, unit_source, problem."""
    units = units or {}
    name = qty_raw = uom_raw = qty_prop = uom_prop = ""
    for prop, path in mapping.items():
        if not path or not path.startswith("bom_material."):
            continue
        value = (row.props.get(prop) or "").strip()
        sub = path.split(".", 1)[1]
        if sub == "product_id":
            name = value
        elif sub == "product_qty":
            qty_raw, qty_prop = value, prop
        elif sub == "product_uom_id":
            uom_raw, uom_prop = value, prop
    if not name:
        return None
    qty, problem = None, ""
    if not qty_raw:
        problem = "no quantity - line not added"
    else:
        try:
            qty = parse_number(qty_raw)
            if qty <= 0:
                problem, qty = "quantity must be above 0 - line not added", None
        except ConversionError:
            problem = f"quantity '{qty_raw}' is not a number - line not added"
    if uom_raw:
        unit, source = uom_raw, f"from Inventor property “{uom_prop}”"
    elif bom_line_unit(mapping, units):
        unit, source = bom_line_unit(mapping, units).get("name") or "", "set on the field mapping"
    else:
        unit, source = "", "None - the material's own unit (Odoo default)"
    return {"name": name, "qty": qty, "qty_text": qty_raw, "unit": unit,
            "unit_source": source, "problem": problem}


def operations_preview(row: ReviewRow, mapping: Dict[str, str]) -> List[dict]:
    """The BoM operations the push would build for ``row`` (same rules as
    odoo_sync_service._operation_lines, without looking anything up in
    Odoo). One dict per mapped slot with a value on this part:
    slot, sequence, workcenter, name, minutes (float), problem."""
    slots: Dict[int, Dict[str, str]] = {}
    for prop, path in mapping.items():
        if not path or not path.startswith(OPERATION_PREFIX) or "." not in path:
            continue
        parent, sub = path.split(".", 1)
        try:
            n = int(parent[len(OPERATION_PREFIX):])
        except ValueError:
            continue
        if 1 <= n <= MAX_OPERATIONS:
            slots.setdefault(n, {})[sub] = (row.props.get(prop) or "").strip()
    out: List[dict] = []
    for n in sorted(slots):
        vals = slots[n]
        wc = vals.get("workcenter_id", "")
        if not wc:
            if vals.get("time_cycle_manual") or vals.get("name"):
                out.append({"slot": n, "sequence": n * 10, "workcenter": "", "name": vals.get("name", ""),
                            "minutes": None, "problem": "no work center - operation not added"})
            continue
        minutes, problem = 0.0, ""
        raw = vals.get("time_cycle_manual", "")
        if raw:
            try:
                minutes = max(parse_number(raw), 0.0)
            except ConversionError:
                problem = f"duration '{raw}' is not a number"
        elif "time_cycle_manual" in vals:
            problem = "no duration in Inventor"
        out.append({"slot": n, "sequence": n * 10, "workcenter": wc, "name": vals.get("name") or wc,
                    "minutes": minutes, "problem": problem})
    return out


def bom_preview(row: ReviewRow, mapping: Dict[str, str], units: Optional[Dict[str, dict]] = None,
                assembly_material: str = "ignore") -> Tuple[List[Tuple[str, str, str]], str]:
    """([(line, qty + unit, tooltip)], note) of the BoM the push would build
    for ``row``: an assembly's parts/sub-assemblies, and for a part (or an
    assembly when assembly_material == "add") the raw-material line."""
    lines: List[Tuple[str, str, str]] = []
    notes: List[str] = []
    for child in row.children:
        lines.append((f"[{child.part_number or '?'}]", f"{child.qty:g} Units",
                      child.description or child.filename))
    mat = raw_material_preview(row, mapping, units)
    if mat is not None:
        if row.children and assembly_material != "add":
            notes.append(f"Material “{mat['name']}” on this assembly is ignored (only parts get a "
                         "raw-material line).")
        elif mat["problem"]:
            lines.append(("Raw material", f"{mat['name']} - {mat['problem']}", ""))
        else:
            unit = mat["unit"] or "(material's unit)"
            lines.append(("Raw material", f"{mat['name']} · {mat['qty']:g} {unit}",
                          f"Unit: {mat['unit_source']}. Odoo converts between units of the same kind; "
                          "a different kind is skipped with a warning."))
    # BoM operations (parts and assemblies), in their Odoo sequence.
    for op in operations_preview(row, mapping):
        label = f"Operation {op['sequence']}"
        if not op["workcenter"]:
            lines.append((label, f"{op['name'] or '?'} - {op['problem']}", ""))
            continue
        text = f"{op['workcenter']} · {op['minutes']:g} min"
        if op["name"] and op["name"] != op["workcenter"]:
            text = f"{op['name']} ({op['workcenter']}) · {op['minutes']:g} min"
        if op["problem"]:
            text += f" ({op['problem']})"
        lines.append((label, text,
                      "Work center found by name (or code) in Odoo. If it doesn't exist it is created only "
                      "when “Create missing work centers automatically” is on; otherwise the operation is "
                      "listed in the push result to create."))
    if not lines and not notes:
        notes.append("No BoM - this part has no raw material or operations mapped." if not row.children else "")
    return lines, " ".join(n for n in notes if n)


# ── CAD properties (mapping page) ───────────────────────────────────────
@dataclass
class PropStats:
    name: str
    values: List[str] = field(default_factory=list)   # distinct, first 50
    count: int = 0                                   # parts carrying a value
    kind: str = "Text"                               # Text | Number | Yes/No | Date | Unknown

    @property
    def sample(self) -> str:
        shown = self.values[:3]
        more = "…" if len(self.values) > 3 else ""
        return ", ".join(shown) + more


_BOOL_WORDS = {
    "aplica", "no aplica", "si", "sí", "no", "yes", "y", "n", "true", "false",
    "1", "0", "x", "-", "n/a", "na", "ok", "activo", "inactivo",
}
_NUM_RE = re.compile(r"^[-+]?\d{1,3}([.,\s]\d{3})*([.,]\d+)?$|^[-+]?\d+([.,]\d+)?$")
# Keep in sync with mapping_rules.convert_value so a property shown as
# "Date" can really be written to a date field.
_DATE_FORMATS = ("%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y",
                 "%m/%d/%Y %I:%M:%S %p", "%d %B %Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S",
                 "%d %B %Y", "%B %d, %Y")


def _infer_kind(values: List[str]) -> str:
    if not values:
        return "Unknown"  # no part carries a value - type can't be told
    low = [v.strip().lower() for v in values]
    if len(set(low)) <= 3 and all(v in _BOOL_WORDS for v in low):
        return "Yes/No"
    cleaned = [re.sub(r"\s*(kg|g|mm|m|cm|€|\$|usd|eur)$", "", v) for v in low]
    if all(_NUM_RE.match(v) for v in cleaned):
        return "Number"
    def is_date(v):
        for fmt in _DATE_FORMATS:
            try:
                datetime.strptime(v.strip(), fmt)
                return True
            except ValueError:
                continue
        return False
    if all(is_date(v) for v in values):
        return "Date"
    return "Text"


def collect_prop_stats(root: ReviewRow) -> Dict[str, PropStats]:
    stats: Dict[str, PropStats] = {}
    for row in unique_rows(root):
        for key, value in (row.props or {}).items():
            value = (value or "").strip()
            st = stats.setdefault(key, PropStats(key))
            if not value:
                continue
            st.count += 1
            if value not in st.values and len(st.values) < 50:
                st.values.append(value)
    for st in stats.values():
        st.kind = _infer_kind(st.values)
    return stats


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", text.lower())


_SYNONYMS = {
    "name": ["descripcion", "description", "nombre", "designacion", "denominacion"],
    "default_code": ["partno", "partnumber", "codigo", "referencia", "reference", "nombrearchivo", "numerodeparte"],
    "weight": ["peso", "weight", "masa", "mass"],
    "volume": ["volumen", "volume"],
    "standard_price": ["costo", "coste", "cost", "costtotalcost", "precio"],
    "barcode": ["codigodebarras", "barcode", "ean"],
}


def suggest_mapping(prop_names: Iterable[str], odoo_fields: Dict[str, dict],
                    current: Dict[str, str],
                    kinds: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Suggest an Odoo field for unmapped properties. Suggestions are
    only proposals - nothing is saved until the user accepts them.
    Never suggests a blocked field, nor a field whose type doesn't fit
    the property's values (``kinds``: property -> Text/Number/Yes/No/Date)."""
    kinds = kinds or {}
    taken = {f for f in current.values() if f}
    by_label = {}
    for fname, meta in odoo_fields.items():
        by_label.setdefault(_norm(meta.get("string", "")), fname)
        by_label.setdefault(_norm(fname), fname)
    out: Dict[str, str] = {}
    for prop in prop_names:
        if current.get(prop):
            continue
        n = _norm(prop)
        candidate = None
        for fname, words in _SYNONYMS.items():
            if n in words and fname in odoo_fields:
                candidate = fname
                break
        if candidate is None and n in by_label:
            candidate = by_label[n]
        if candidate and (is_blocked(candidate) or (
                kinds.get(prop) and not kind_fits(kinds[prop], odoo_fields[candidate].get("type")))):
            candidate = None
        if candidate and candidate not in taken:
            out[prop] = candidate
            taken.add(candidate)
    return out

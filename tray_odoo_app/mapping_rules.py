"""Rules that keep the CAD-property -> Odoo-field mapping safe.

Pure Python (no Qt, no Odoo calls) so the mapping page, the push
pre-check and odoo_sync_service all apply exactly the same rules.

Why this exists: a Text property (e.g. "Material" = "CHAPA LAMINADO")
was mapped to ``product.template.active``. The old boolean conversion
turned every non-"yes" value into False, so every product was created
ARCHIVED and the push then failed with "No product variant found".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

# Fields a CAD property must never write: record lifecycle, identity,
# ownership, product type/stock behaviour, and fields the connector
# itself manages (images, BoMs). They are removed from the dropdown,
# rejected on save, and stripped again right before create/write.
BLOCKED_FIELDS = frozenset({
    "id", "active", "company_id", "currency_id", "cost_currency_id",
    "product_tmpl_id", "product_variant_id", "product_variant_ids",
    "product_variant_count", "attribute_line_ids",
    "create_uid", "create_date", "write_uid", "write_date", "display_name",
    "type", "detailed_type", "is_storable", "tracking",
    "uom_id", "uom_po_id",
    "image_1920", "image_1024", "image_512", "image_256", "image_128",
    "bom_ids", "bom_line_ids", "route_ids", "seller_ids", "variant_seller_ids",
    "sequence", "priority", "color",
})
BLOCKED_PREFIXES = ("message_", "activity_", "website_message", "property_", "__")

# Relational fields the connector knows how to fill (Odoo-style "›" paths):
# * "lookup": a many2one found BY NAME in Odoo (never created) -> categ_id
# * "line":   a one2many line on the product, one line per key record
#             (vendor) -> "seller_ids.partner_id", "seller_ids.price", ...
RELATIONAL = {
    "categ_id": {"kind": "lookup", "model": "product.category", "label": "Product Category",
                 "help": "Found by name in Odoo (e.g. “All / Saleable”). Created automatically under “All” if missing."},
    "seller_ids": {"kind": "line", "model": "product.supplierinfo", "label": "Vendors",
                   "key": "partner_id", "key_model": "res.partner", "key_label": "Vendor",
                   "help": "Vendor line on the product's Purchase tab. One line per vendor; "
                           "vendors added by hand in Odoo are kept.",
                   "hint": "one line per vendor"},
    # Raw material as a BoM component of the part / assembly itself.
    # Virtual target (not a product.template field): the push adds one
    # mrp.bom.line "Component  Qty  UoM" to the product's connector BoM.
    "bom_material": {"kind": "component", "model": "mrp.bom.line", "label": "Bill of Materials",
                     "key": "product_id", "key_model": "product.product", "key_label": "Component",
                     "subs": {
                         "product_id": {"string": "Component (raw material)", "type": "many2one",
                                        "relation": "product.product",
                                        "help": "Raw-material product, found by name (or Internal Reference)."},
                         "product_qty": {"string": "Quantity", "type": "float",
                                         "help": "Quantity of the component per 1 unit of this product."},
                         "product_uom_id": {"string": "Unit of measure", "type": "many2one",
                                            "relation": "uom.uom",
                                            "help": "Found by name (kg, m, Units…). Empty = the component's "
                                                    "own unit. Must be in the same category as the "
                                                    "component's unit."},
                     },
                     "help": "Adds the raw material as a component line of this product's BoM.",
                     "hint": "raw material added as a BoM component"},
}

# BoM operations (Odoo: BoM > Operations tab = mrp.routing.workcenter).
# Virtual targets like bom_material: "bom_operation_1.workcenter_id", ...
# One slot per Inventor process (e.g. Proceso 1 / Tiempo 1). Work centers
# are found by name in Odoo and never created.
MAX_OPERATIONS = 5
OPERATION_PREFIX = "bom_operation_"
for _n in range(1, MAX_OPERATIONS + 1):
    RELATIONAL[f"{OPERATION_PREFIX}{_n}"] = {
        "kind": "operation", "model": "mrp.routing.workcenter", "label": f"BoM Operation {_n}",
        "key": "workcenter_id", "key_model": "mrp.workcenter", "key_label": "Work center",
        "sequence": _n * 10,
        "subs": {
            "workcenter_id": {"string": "Work center", "type": "many2one", "relation": "mrp.workcenter",
                              "help": "Work center found by name (or code) in Odoo, e.g. “Laser”. "
                                      "Not created if missing - the operation is skipped with a warning."},
            "name": {"string": "Operation name", "type": "char",
                     "help": "Name of the operation. Empty = the work center's name."},
            "time_cycle_manual": {"string": "Duration (minutes)", "type": "float",
                                  "help": "Manual duration in minutes per 1 unit of this product."},
        },
        "help": f"Operation {_n} on this product's BoM (Operations tab): work center, name and duration.",
        "hint": f"operation {_n} on the BoM",
    }
del _n


def operation_slot(field_path: str) -> int:
    """'bom_operation_2.workcenter_id' -> 2; anything else -> 0."""
    parent, _sub = split_path(field_path)
    if parent.startswith(OPERATION_PREFIX):
        try:
            return int(parent[len(OPERATION_PREFIX):])
        except ValueError:
            return 0
    return 0
# Sub-fields of a line that must never be written from Inventor.
LINE_BLOCKED = frozenset({
    "id", "product_tmpl_id", "product_id", "product_variant_count", "company_id", "currency_id",
    "sequence", "create_uid", "create_date", "write_uid", "write_date", "display_name",
})


def split_path(name: str):
    """'seller_ids.price' -> ('seller_ids', 'price'); 'weight' -> ('', 'weight')."""
    if "." in (name or ""):
        parent, sub = name.split(".", 1)
        return parent, sub
    return "", name


def is_blocked(field_name: str) -> bool:
    parent, sub = split_path(field_name)
    if parent:
        spec = RELATIONAL.get(parent)
        if spec is not None and spec["kind"] in ("component", "operation"):
            return sub not in spec["subs"]
        return (spec is None or spec["kind"] != "line" or "." in sub
                or sub in LINE_BLOCKED or sub.startswith(BLOCKED_PREFIXES))
    if field_name in RELATIONAL and RELATIONAL[field_name]["kind"] == "lookup":
        return False
    return field_name in BLOCKED_FIELDS or field_name.startswith(BLOCKED_PREFIXES)


# ── Value conversion ────────────────────────────────────────────────────
TRUE_WORDS = {"1", "true", "yes", "y", "si", "sí", "s", "x", "aplica", "activo", "active", "verdadero", "on", "ok"}
FALSE_WORDS = {"0", "false", "no", "n", "no aplica", "inactivo", "inactive", "falso", "off"}
EMPTY_WORDS = {"", "-", "n/a", "na"}


class ConversionError(ValueError):
    """Raised when a CAD value cannot be safely converted for a field."""


def parse_number(text: str) -> float:
    """'10.50', '10,50', '1.234,56', '1,234.56', '5.83 kg', 'Rs 120' -> float."""
    s = re.sub(r"[^\d,.\-+eE]", "", str(text or ""))
    s = s.strip(".,")
    if not re.search(r"\d", s):
        raise ConversionError(f"'{text}' is not a number")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):          # 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:                                    # 1,234.56
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        # "1,234" (thousands) vs "10,50" (decimal comma)
        if len(tail) == 3 and head and "," not in head and len(head) <= 3 and head.lstrip("-+") != "0":
            s = head + tail
        else:
            s = s.replace(",", ".") if s.count(",") == 1 else s.replace(",", "")
    try:
        return float(s)
    except ValueError as exc:
        raise ConversionError(f"'{text}' is not a number") from exc


_DATE_FORMATS = (
    "%m/%d/%Y %I:%M:%S %p", "%d %B %Y %I:%M:%S %p", "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%d.%m.%Y",
    "%d %B %Y", "%B %d, %Y",
)


def convert_value(text, field_type: Optional[str], selection: Optional[list] = None):
    """Convert one raw CAD property string for an Odoo field type.

    Returns None for an empty value (nothing to write). Raises
    ConversionError when the value doesn't fit - it is never guessed
    (in particular, unknown text is never turned into False).
    """
    raw = str(text if text is not None else "").strip()
    if raw.lower() in EMPTY_WORDS:
        return None
    if field_type in ("float", "monetary"):
        return parse_number(raw)
    if field_type == "integer":
        value = parse_number(raw)
        if value != int(value):
            raise ConversionError(f"'{raw}' is not a whole number")
        return int(value)
    if field_type == "boolean":
        low = raw.lower()
        if low in TRUE_WORDS:
            return True
        if low in FALSE_WORDS:
            return False
        raise ConversionError(f"'{raw}' is not Yes/No")
    if field_type in ("date", "datetime"):
        for fmt in _DATE_FORMATS:
            try:
                d = datetime.strptime(raw, fmt)
            except ValueError:
                continue
            return d.strftime("%Y-%m-%d" if field_type == "date" else "%Y-%m-%d %H:%M:%S")
        raise ConversionError(f"'{raw}' is not a date")
    if field_type == "many2one":
        return raw  # a name - looked up in Odoo at push time
    if field_type == "selection" and selection:
        low = raw.lower()
        for key, label in selection:
            if low in (str(key).lower(), str(label).lower()):
                return key
        raise ConversionError(
            f"'{raw}' is not one of: " + ", ".join(str(lbl) for _k, lbl in selection[:8]))
    return raw  # char / text / html


# CAD property kinds (review_model._infer_kind) -> Odoo types they can fill.
KIND_COMPATIBLE = {
    "Text": {"char", "text", "html", "selection", "many2one"},
    "Number": {"char", "text", "float", "monetary", "integer", "many2one"},
    "Yes/No": {"char", "text", "boolean", "selection"},
    "Date": {"char", "text", "date", "datetime"},
}


# Odoo field types shown on screen.
TYPE_LABELS = {
    "char": "Text", "text": "Long text", "html": "Rich text", "selection": "Selection",
    "float": "Decimal", "monetary": "Amount", "integer": "Whole number",
    "boolean": "Yes/No", "date": "Date", "datetime": "Date & time",
    "many2one": "Lookup", "one2many": "Lines",
}


def kind_fits(kind: Optional[str], field_type: Optional[str]) -> bool:
    """Can a CAD property of ``kind`` fill an Odoo field of ``field_type``?
    "Unknown" (no values seen in this assembly) fits anything - its values
    are checked again at push time."""
    if not kind or kind == "Unknown" or not field_type:
        return True
    return field_type in KIND_COMPATIBLE.get(kind, KIND_COMPATIBLE["Text"])


# ── Mapping validation ─────────────────────────────────────────────────
@dataclass
class MappingIssue:
    level: str      # "error" blocks save / push, "warning" is informational
    prop: str       # CAD property ("" = whole mapping)
    field: str      # Odoo field
    message: str

    def __str__(self) -> str:
        return f"{self.prop} → {self.field}: {self.message}" if self.prop else self.message


def validate_mapping(mapping: Dict[str, str], odoo_fields: Dict[str, dict],
                     samples: Optional[Dict[str, Iterable[str]]] = None,
                     part_counts: Optional[Dict[str, int]] = None,
                     kinds: Optional[Dict[str, str]] = None) -> List[MappingIssue]:
    """Check a {cad_property: odoo_field} mapping.

    ``odoo_fields`` is OdooClient.list_writable_fields() output. When it is
    empty (Odoo unreachable) only the checks that don't need it are run.
    ``samples`` are the property values seen in the current assembly.
    ``part_counts`` is how many parts carry a value for each property
    (used to spot repeated values for fields that must be unique).
    ``kinds`` is the TYPE shown for each property (Text / Number / Yes/No /
    Date / Unknown); a field whose type doesn't fit it is an error.
    """
    samples = samples or {}
    issues: List[MappingIssue] = []
    active = {p: f for p, f in mapping.items() if f}

    for prop, fname in active.items():
        if is_blocked(fname):
            issues.append(MappingIssue(
                "error", prop, fname,
                "this Odoo field is managed by Odoo / the connector and cannot be filled "
                "from a CAD property (e.g. 'Active' would archive the products)."))
            continue
        if odoo_fields and fname not in odoo_fields:
            issues.append(MappingIssue(
                "error", prop, fname,
                "field does not exist or is read-only in this Odoo database "
                "(mapping saved for another database?)."))
            continue
        meta = odoo_fields.get(fname) or {}
        ftype = meta.get("type")
        kind = (kinds or {}).get(prop)
        if not kind_fits(kind, ftype):
            issues.append(MappingIssue(
                "error", prop, fname,
                f"a {kind} property cannot fill '{meta.get('string') or fname}' "
                f"({TYPE_LABELS.get(ftype, ftype)} field)."))
            continue
        bad = []
        for value in list(samples.get(prop, []))[:50]:
            try:
                convert_value(value, ftype, meta.get("selection"))
            except ConversionError:
                bad.append(str(value))
        if bad:
            label = meta.get("string") or fname
            issues.append(MappingIssue(
                "error", prop, fname,
                f"values like {', '.join(repr(b) for b in bad[:3])} don't fit "
                f"'{label}' ({ftype})."))

    targets: Dict[str, List[str]] = {}
    for prop, fname in active.items():
        targets.setdefault(fname, []).append(prop)
    for fname, props in targets.items():
        if len(props) > 1:
            issues.append(MappingIssue(
                "error", ", ".join(props), fname,
                f"{len(props)} properties write the same Odoo field - only one value can be kept."))

    # Line fields (e.g. Vendors › Price) need the line's key (Vendors › Vendor).
    for parent, spec in RELATIONAL.items():
        if spec["kind"] not in ("line", "component", "operation"):
            continue
        key_path = f"{parent}.{spec['key']}"
        others = [p for p, f in active.items() if f.startswith(parent + ".") and f != key_path]
        if others and key_path not in targets:
            for prop in others:
                issues.append(MappingIssue(
                    "error", prop, active[prop],
                    f"also map a property to “{spec['label']} › {spec.get('key_label', spec['key'])}” - "
                    f"it decides which {spec.get('key_label', spec['key']).lower()} line this value goes on."))

    # Fields Odoo requires to be unique across products.
    counts = part_counts or {}
    for fname in UNIQUE_FIELDS:
        for prop in targets.get(fname, []):
            distinct = len(set(samples.get(prop, [])))
            if distinct and counts.get(prop, 0) > distinct:
                issues.append(MappingIssue(
                    "error", prop, fname,
                    f"{counts[prop]} parts share only {distinct} different value(s), but Odoo "
                    "requires a unique value per product - the duplicates would be rejected."))
    return issues


UNIQUE_FIELDS = ("barcode",)


def has_errors(issues: Iterable[MappingIssue]) -> bool:
    return any(i.level == "error" for i in issues)


# ── Units per mapping ────────────────────────────────────────────────────
# Each mapping row can carry an Odoo unit ("the Inventor value is in this
# unit"). Stored in <mapping>_options.json as
#   "units": {"<property>": {"id": <uom.uom id>, "name": "kg"}}
# so field_mapping.json keeps its simple {property: field} format.
# Today the unit is used for the raw-material BoM line (row mapped to
# Bill of Materials › Quantity) and shown in the previews; converting other
# number fields to their Odoo unit is planned next.
QTY_PATH = "bom_material.product_qty"
COMPONENT_PATH = "bom_material.product_id"
UOM_PATH = "bom_material.product_uom_id"
NUMERIC_TYPES = frozenset({"float", "integer", "monetary"})


def unit_applies(field_path: str, meta: Optional[dict]) -> bool:
    """A unit can be chosen for number targets and for the Bill of Materials
    Component / Quantity rows (it becomes the BoM line's unit)."""
    if field_path in (QTY_PATH, COMPONENT_PATH):
        return True
    return bool(meta) and meta.get("type") in NUMERIC_TYPES


def bom_line_unit(mapping: Dict[str, str], units: Dict[str, dict]) -> Optional[dict]:
    """Unit set on the Quantity row, else on the Component row, else None."""
    for path in (QTY_PATH, COMPONENT_PATH):
        prop = next((p for p, f in mapping.items() if f == path), None)
        if prop and (units or {}).get(prop):
            return units[prop]
    return None


def load_units(options: dict, mapping: Dict[str, str]) -> Dict[str, dict]:
    """{property: {"id", "name"}} for mapped properties. Migrates the old
    single "Bill of Materials" unit setting onto the Quantity row."""
    units = (options or {}).get("units")
    out: Dict[str, dict] = {}
    if isinstance(units, dict):
        for prop, u in units.items():
            if prop in mapping and isinstance(u, dict) and u.get("id"):
                try:
                    out[str(prop)] = {"id": int(u["id"]), "name": str(u.get("name") or "")}
                except (TypeError, ValueError):
                    continue
        return out
    if (options or {}).get("bom_uom_mode") == "fixed" and options.get("bom_uom_id"):
        qty_prop = next((p for p, f in mapping.items() if f == QTY_PATH), None)
        if qty_prop:
            out[qty_prop] = {"id": int(options["bom_uom_id"]), "name": str(options.get("bom_uom_name") or "")}
    return out


# ── Review edits ─────────────────────────────────────────────────────────
# Values changed on the "Review parts" screen, per unique part:
#   {odoo_field_path: value}   e.g. {"name": "PLATE A", "bom_operation_1.workcenter_id": "Laser"}
# They are applied on top of the Inventor properties by apply_review_edits():
# the property already mapped to that Odoo field gets the edited value; a field
# with no mapped property gets a synthetic one ("__review__:<field>") added to
# the mapping. The review preview and the push both use this, so what the user
# sees is exactly what is sent. The Inventor files are never changed.
REVIEW_PREFIX = "__review__:"


def apply_review_edits(props: Dict[str, str], mapping: Dict[str, str],
                       edits: Optional[Dict[str, str]]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(props, mapping) with ``edits`` applied - new dicts, inputs untouched."""
    if not edits:
        return props, mapping
    props = dict(props or {})
    mapping = dict(mapping or {})
    by_field: Dict[str, str] = {}
    for prop, fname in mapping.items():
        if fname and fname not in by_field:
            by_field[fname] = prop
    for fname, value in edits.items():
        prop = by_field.get(fname)
        if prop is None:
            prop = REVIEW_PREFIX + fname
            mapping[prop] = fname
            by_field[fname] = prop
        props[prop] = "" if value is None else str(value)
    return props, mapping


def is_review_prop(prop: str) -> bool:
    return str(prop or "").startswith(REVIEW_PREFIX)


# ── Raw-material code in a material name ────────────────────────────────
# Material names (customer convention) carry the Odoo internal reference after the
# last " - ", e.g. "TREF RED 12,7 (SAE 1010) X 6000 - 1029002". The name
# part differs from the Odoo product name, so the code is what matches.
_MATERIAL_CODE_RE = re.compile(r"\s-\s*([A-Za-z0-9][A-Za-z0-9._/]*)\s*$")


def material_code_suffix(name: str) -> str:
    """'CHAPA 6,35 mm - 1012010' -> '1012010'; '' when there is none."""
    m = _MATERIAL_CODE_RE.search(str(name or ""))
    return m.group(1) if m else ""


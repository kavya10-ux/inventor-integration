"""Conditional rules: "IF an Inventor property ... THEN send this value to
this Odoo field".

Pure Python (no Qt, no Odoo calls) so the Rules page preview, the Review
screen and the push all apply exactly the same logic.

Example (the client's raw-material rule):

    IF  Materia Prima  equals  Perfilería
    THEN  Bill of Materials › Quantity  =  value of property  "Cut list: LENGTH"

Where rules sit in the pipeline (per part):

    Inventor properties  ->  field mapping  ->  RULES  ->  review edits

* Conditions are always tested on the ORIGINAL Inventor values, so one
  rule never changes what another rule sees.
* Rules are evaluated top to bottom. For each Odoo field the FIRST matching
  rule wins; later rules don't overwrite a field an earlier rule set.
* A value typed on the Review screen still wins over any rule.
* Rules never touch the Inventor files.

Storage: <mapping>_rules.json next to field_mapping.json:

    {"version": 1, "rules": [
        {"name": "Profiles by length", "enabled": true,
         "applies_to": "parts",            # parts | assemblies | all
         "match": "all",                   # all | any
         "conditions": [{"property": "Materia Prima", "op": "equals",
                         "value": "Perfilería"}],
         "actions": [{"field": "bom_material.product_qty", "mode": "property",
                      "source": "Cut list: LENGTH", "factor": 1}]}
    ]}

Action modes:
    property  - take the value of another Inventor property (``source``),
                optionally multiplied by ``factor`` when it is a number
    fixed     - always send ``value`` (e.g. Quantity = 1)
    clear     - send nothing for this field. Clearing the Bill of Materials
                Component removes the whole raw-material line (component,
                quantity and unit) for that part.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .mapping_rules import ConversionError, parse_number

RULE_PREFIX = "__rule__:"
BOM_PREFIX = "bom_material."
COMPONENT_PATH = "bom_material.product_id"

OPERATORS = [
    # key, label, needs a value
    ("equals", "equals", True),
    ("not_equals", "is not", True),
    ("in", "is one of (comma separated)", True),
    ("contains", "contains", True),
    ("starts_with", "starts with", True),
    ("is_empty", "is empty", False),
    ("is_not_empty", "is not empty", False),
]
OPERATOR_LABELS = {k: lbl for k, lbl, _v in OPERATORS}
OPERATOR_NEEDS_VALUE = {k: v for k, _l, v in OPERATORS}

MODES = [
    ("property", "value of property"),
    ("fixed", "fixed value"),
    ("clear", "nothing (don't send)"),
]
MODE_LABELS = dict(MODES)

APPLIES_TO = [("parts", "Parts only"), ("assemblies", "Assemblies only"), ("all", "Parts and assemblies")]
APPLIES_LABELS = dict(APPLIES_TO)


# ── Model ───────────────────────────────────────────────────────────────
@dataclass
class Condition:
    property: str = ""
    op: str = "equals"
    value: str = ""

    def to_dict(self) -> dict:
        return {"property": self.property, "op": self.op, "value": self.value}

    @classmethod
    def from_dict(cls, d: dict) -> "Condition":
        op = str(d.get("op") or "equals")
        return cls(str(d.get("property") or ""), op if op in OPERATOR_LABELS else "equals",
                   str(d.get("value") if d.get("value") is not None else ""))


@dataclass
class Action:
    field: str = ""
    mode: str = "property"
    source: str = ""        # property name (mode "property")
    value: str = ""         # fixed value (mode "fixed")
    factor: float = 1.0     # multiplier for numeric values (mode "property")

    def to_dict(self) -> dict:
        d = {"field": self.field, "mode": self.mode}
        if self.mode == "property":
            d["source"] = self.source
            if self.factor not in (None, 1, 1.0):
                d["factor"] = self.factor
        elif self.mode == "fixed":
            d["value"] = self.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Action":
        mode = str(d.get("mode") or "property")
        try:
            factor = float(d.get("factor", 1) or 1)
        except (TypeError, ValueError):
            factor = 1.0
        return cls(str(d.get("field") or ""), mode if mode in MODE_LABELS else "property",
                   str(d.get("source") or ""),
                   str(d.get("value") if d.get("value") is not None else ""), factor)


@dataclass
class Rule:
    name: str = "New rule"
    enabled: bool = True
    applies_to: str = "parts"
    match: str = "all"
    conditions: List[Condition] = field(default_factory=list)
    actions: List[Action] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "enabled": self.enabled, "applies_to": self.applies_to,
                "match": self.match,
                "conditions": [c.to_dict() for c in self.conditions],
                "actions": [a.to_dict() for a in self.actions]}

    @classmethod
    def from_dict(cls, d: dict) -> "Rule":
        applies = str(d.get("applies_to") or "parts")
        return cls(
            name=str(d.get("name") or "Rule"),
            enabled=bool(d.get("enabled", True)),
            applies_to=applies if applies in APPLIES_LABELS else "parts",
            match="any" if str(d.get("match")) == "any" else "all",
            conditions=[Condition.from_dict(c) for c in d.get("conditions") or [] if isinstance(c, dict)],
            actions=[Action.from_dict(a) for a in d.get("actions") or [] if isinstance(a, dict)],
        )

    def summary(self, field_labels: Optional[Dict[str, str]] = None) -> str:
        """One line, e.g. 'IF Materia Prima equals Perfilería → Quantity = Cut list: LENGTH'."""
        labels = field_labels or {}
        conds = f" {'and' if self.match == 'all' else 'or'} ".join(
            f"{c.property or '?'} {OPERATOR_LABELS.get(c.op, c.op)}"
            + (f" {c.value}" if OPERATOR_NEEDS_VALUE.get(c.op) else "")
            for c in self.conditions) or "always"
        acts = "; ".join(_action_text(a, labels) for a in self.actions) or "(no action)"
        return f"IF {conds}  →  {acts}"


def _action_text(a: Action, labels: Dict[str, str]) -> str:
    target = labels.get(a.field) or a.field or "?"
    if a.mode == "property":
        f = f" × {a.factor:g}" if a.factor not in (None, 1, 1.0) else ""
        return f"{target} = {a.source or '?'}{f}"
    if a.mode == "fixed":
        return f"{target} = “{a.value}”"
    return f"{target}: don't send"


# ── Load / save ─────────────────────────────────────────────────────────
def rules_path_for(mapping_path: Path) -> Path:
    return mapping_path.with_name(mapping_path.stem + "_rules.json")


def load_rules(path: Optional[Path]) -> List[Rule]:
    if path is None or not Path(path).exists():
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    items = data.get("rules") if isinstance(data, dict) else data
    return [Rule.from_dict(r) for r in items or [] if isinstance(r, dict)]


def save_rules(path: Path, rules: Iterable[Rule]) -> None:
    payload = {"version": 1, "rules": [r.to_dict() for r in rules]}
    Path(path).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


# ── Evaluation ──────────────────────────────────────────────────────────
def norm(text) -> str:
    """Case-, accent- and space-insensitive: 'Perfilería ' == 'perfileria'."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip().casefold()


def prop_value(props: Dict[str, str], name: str) -> str:
    """Value of property ``name``; the NAME is matched ignoring case, accents
    and spaces too ("Materia prima" on one file, "Materia Prima" on another)."""
    if name in props:
        return props.get(name) or ""
    key = norm(name)
    for k, v in props.items():
        if norm(k) == key:
            return v or ""
    return ""


def condition_matches(cond: Condition, props: Dict[str, str]) -> bool:
    raw = prop_value(props, cond.property)
    value = norm(raw)
    target = norm(cond.value)
    op = cond.op
    if op == "is_empty":
        return value == ""
    if op == "is_not_empty":
        return value != ""
    if op == "equals":
        return value == target
    if op == "not_equals":
        return value != target
    if op == "in":
        return value in {norm(x) for x in str(cond.value or "").split(",") if norm(x)}
    if op == "contains":
        return bool(target) and target in value
    if op == "starts_with":
        return bool(target) and value.startswith(target)
    return False


def rule_matches(rule: Rule, props: Dict[str, str], is_assembly: bool) -> bool:
    if not rule.enabled or not rule.actions:
        return False
    if rule.applies_to == "parts" and is_assembly:
        return False
    if rule.applies_to == "assemblies" and not is_assembly:
        return False
    if not rule.conditions:
        return True
    hits = (condition_matches(c, props) for c in rule.conditions)
    return all(hits) if rule.match == "all" else any(hits)


def _action_value(action: Action, props: Dict[str, str]) -> Tuple[str, Optional[str]]:
    """(value, warning). Value '' = send nothing."""
    if action.mode == "fixed":
        return str(action.value or "").strip(), None
    if action.mode == "clear":
        return "", None
    raw = str(prop_value(props, action.source)).strip()
    if not raw:
        return "", f"property “{action.source}” is empty"
    if action.factor not in (None, 1, 1.0):
        try:
            return f"{parse_number(raw) * float(action.factor):.6g}", None
        except ConversionError:
            return raw, f"“{raw}” in {action.source} is not a number - factor not applied"
    return raw, None


@dataclass
class RuleResult:
    props: Dict[str, str]
    mapping: Dict[str, str]
    applied: Dict[str, str] = field(default_factory=dict)    # odoo field -> rule name
    warnings: List[str] = field(default_factory=list)


def apply_rules(props: Dict[str, str], mapping: Dict[str, str], rules: Iterable[Rule],
                is_assembly: bool = False) -> RuleResult:
    """Return new (props, mapping) with the matching rules applied.

    The value for a target field is written into the property already mapped
    to that field; a field with no mapped property gets a synthetic one
    ("__rule__:<field>") added to the returned mapping (same idea as review
    edits). Inputs are never modified.
    """
    original = dict(props or {})
    out_props = dict(original)
    out_map = dict(mapping or {})
    result = RuleResult(out_props, out_map)
    rules = [r for r in (rules or []) if r.enabled]
    if not rules:
        return result

    def prop_for(fname: str) -> str:
        prop = next((p for p, f in out_map.items() if f == fname), None)
        if prop is None:
            prop = RULE_PREFIX + fname
            out_map[prop] = fname
        return prop

    for rule in rules:
        if not rule_matches(rule, original, is_assembly):
            continue
        for action in rule.actions:
            fname = action.field
            if not fname or fname in result.applied:
                continue
            value, warn = _action_value(action, original)
            if warn:
                result.warnings.append(f"Rule “{rule.name}”: {warn}")
            if fname == COMPONENT_PATH and action.mode == "clear":
                # No raw-material line at all: clear component, quantity, unit.
                for p, f in list(out_map.items()):
                    if f.startswith(BOM_PREFIX) and f not in result.applied:
                        out_props[p] = ""
                        result.applied[f] = rule.name
                continue
            if not value and action.mode == "property":
                # Source empty: leave the mapped value alone (and say so).
                result.applied[fname] = rule.name
                out_props[prop_for(fname)] = ""
                continue
            out_props[prop_for(fname)] = value
            result.applied[fname] = rule.name
    return result


def matching_rule_names(props: Dict[str, str], rules: Iterable[Rule], is_assembly: bool) -> List[str]:
    return [r.name for r in rules or [] if rule_matches(r, props, is_assembly)]


def is_rule_prop(prop: str) -> bool:
    return str(prop or "").startswith(RULE_PREFIX)


def validate_rules(rules: Iterable[Rule]) -> List[str]:
    """Problems that make a rule do nothing (shown on the Rules page)."""
    problems = []
    for i, r in enumerate(rules or [], 1):
        tag = f"Rule {i} “{r.name}”"
        if not r.actions:
            problems.append(f"{tag}: add at least one action (THEN …).")
        for c in r.conditions:
            if not c.property:
                problems.append(f"{tag}: a condition has no property.")
            elif OPERATOR_NEEDS_VALUE.get(c.op) and not str(c.value).strip():
                problems.append(f"{tag}: condition on “{c.property}” needs a value.")
        for a in r.actions:
            if not a.field:
                problems.append(f"{tag}: an action has no Odoo field.")
            elif a.mode == "property" and not a.source:
                problems.append(f"{tag}: action for “{a.field}” needs a source property.")
            elif a.mode == "fixed" and not str(a.value).strip():
                problems.append(f"{tag}: action for “{a.field}” needs a value.")
    return problems


# ── Default rules ───────────────────────────────────────────────────────
# Loaded into the Rules tab the first time (no rules file yet) and by
# "Restore default rules". After that the rules are the user's own.
QTY = "bom_material.product_qty"
UOM = "bom_material.product_uom_id"


def default_rules() -> List[Rule]:
    """The client's raw-material rules (call 2026-12-03): the quantity by
    Materia Prima, plus the unit for a raw material the connector has to
    create (an existing material keeps its own unit in Odoo)."""
    def r(name, value, qty: Action, unit: str):
        return Rule(name=name, applies_to="parts",
                    conditions=[Condition("Materia Prima", "equals", value)],
                    actions=[qty, Action(UOM, "fixed", value=unit)])
    return [
        r("Sheet metal (Chapas): weight in kg", "Chapas", Action(QTY, "property", source="Peso"), "kg"),
        r("Profiles (Perfilería): length in mm", "Perfilería",
          Action(QTY, "property", source="Cut list: LENGTH"), "mm"),
        r("Castings (Fundición): 1 unit", "Fundición", Action(QTY, "fixed", value="1"), "Units"),
    ]

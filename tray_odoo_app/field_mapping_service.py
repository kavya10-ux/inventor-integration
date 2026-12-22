from __future__ import annotations

import json
from pathlib import Path
from typing import Dict


class FieldMappingService:
    """Loads/saves the user-configured CAD-property -> Odoo-field mapping.

    The mapping is a flat ``{cad_property_name: odoo_field_name}`` dict
    persisted to a small JSON file next to the Odoo login config. It is
    set up (and edited) from the "Field Mapping" tab of the assembly
    review dialog and is then re-used automatically on every future push
    until the user opens that tab again and changes something.

    A property that is absent from the mapping, or mapped to an empty
    string, is treated as "ignored" - its value is read off the CAD file
    but never written to Odoo.
    """

    def __init__(self, path: Path):
        self.path = path

    def load_mapping(self) -> Dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if v}

    # Connector options (e.g. what to do when a vendor isn't in Odoo) live
    # next to the mapping, in <mapping>_options.json.
    # missing_vendor / missing_material / missing_workcenter: "warn" | "create"
    # missing_category: "create" (default) | "warn"
    # assembly_material: "ignore" (only parts get raw-material BoM lines) | "add"
    DEFAULT_OPTIONS = {"missing_vendor": "warn", "missing_material": "warn", "missing_workcenter": "warn",
                       "missing_category": "create", "assembly_material": "ignore",
                       # one mapped value copied to more fields: {source field: [other fields]}
                       "also_fill": {"description": ["description_purchase", "description_picking"]}}

    @property
    def options_path(self) -> Path:
        return self.path.with_name(self.path.stem + "_options.json")

    def load_options(self) -> dict:
        opts = dict(self.DEFAULT_OPTIONS)
        try:
            data = json.loads(self.options_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                opts.update({str(k): v for k, v in data.items()})
        except Exception:
            pass
        return opts

    def save_options(self, options: dict) -> None:
        merged = self.load_options()
        merged.update(options)
        self.options_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")

    # Conditional rules (Rules tab) live in <mapping>_rules.json.
    @property
    def rules_path(self) -> Path:
        from .rules_engine import rules_path_for
        return rules_path_for(self.path)

    def load_rules(self):
        from .rules_engine import load_rules
        return load_rules(self.rules_path)

    def save_rules(self, rules) -> None:
        from .rules_engine import save_rules
        save_rules(self.rules_path, rules)

    def save_mapping(self, mapping: Dict[str, str]) -> None:
        cleaned = {str(k): str(v) for k, v in mapping.items() if v}
        self.path.write_text(
            json.dumps(cleaned, indent=2, ensure_ascii=False), encoding="utf-8"
        )
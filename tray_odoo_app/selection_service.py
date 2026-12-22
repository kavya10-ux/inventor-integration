from __future__ import annotations

from typing import Dict, List, Set, Tuple

from .cad_reader import flatten_nodes
from .models import AssemblyDocument, ComponentNode, SelectionResult


class BomSelectionService:
    def build_flat_selection(self, tree_nodes: List[ComponentNode]) -> List[ComponentNode]:
        return flatten_nodes(tree_nodes)

    def filter_selected(self, assembly: AssemblyDocument, checked_ids: Set[str]) -> SelectionResult:
        flat_nodes = flatten_nodes(assembly.children)
        selected_nodes = [node for node in flat_nodes if node.node_id in checked_ids]
        excluded_nodes = [node for node in flat_nodes if node.node_id not in checked_ids]
        selected_top_level_bom_lines = self.build_odoo_bom_lines(selected_nodes)
        return SelectionResult(
            selected_nodes=selected_nodes,
            selected_top_level_bom_lines=selected_top_level_bom_lines,
            excluded_nodes=excluded_nodes,
        )

    def build_odoo_bom_lines(self, nodes: List[ComponentNode]) -> List[dict]:
        aggregated: Dict[Tuple[str, str], dict] = {}
        for node in nodes:
            key = (node.path.lower(), node.configuration.lower())
            if key in aggregated:
                aggregated[key]["qty"] += 1.0
                continue
            aggregated[key] = {
                "filename": node.filename,
                "path": node.path,
                "configuration": node.configuration,
                "part_number": node.part_number,
                "description": node.description,
                "revision": node.revision,
                "material": node.material,
                "cost": node.cost,
                "uom": node.uom,
                "vendor": node.vendor,
                "status": node.status,
                "project": node.project,
                "date_completed": node.date_completed,
                "qty": 1.0,
                "warnings": list(node.warnings),
                "raw_props": dict(node.raw_props),
            }
        return list(aggregated.values())

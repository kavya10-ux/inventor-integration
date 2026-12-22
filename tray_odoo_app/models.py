from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class AppConfig:
    odoo_url: str = ""
    db: str = ""
    username: str = ""
    password: str = ""
    last_source_mode: str = "active"
    last_mapped_path: str = ""
    # When True (default / recommended) HTTPS connections verify the
    # server's certificate exactly like a browser would. Only set this to
    # False for a server you already trust on a local/private network
    # (e.g. a self-signed certificate on a LAN Odoo instance) - disabling
    # it defeats the purpose of HTTPS if the connection isn't otherwise
    # trusted.
    verify_ssl: bool = True


@dataclass
class ComponentNode:
    node_id: str
    filename: str
    path: str
    configuration: str
    part_number: str
    description: str
    revision: str
    material: str
    cost: str
    uom: str
    vendor: str
    status: str
    project: str
    date_completed: str
    file_ext: str
    level: int = 0
    qty: float = 1.0
    warnings: List[str] = field(default_factory=list)
    raw_props: Dict[str, str] = field(default_factory=dict)
    children: List["ComponentNode"] = field(default_factory=list)
    is_assembly: bool = False
    parent_id: Optional[str] = None


@dataclass
class AssemblyDocument:
    source_mode: str
    filename: str
    full_path: str
    configuration: str
    part_number: str
    description: str
    properties: Dict[str, str] = field(default_factory=dict)
    children: List[ComponentNode] = field(default_factory=list)
    # True when the document is a single part (.ipt) instead of an
    # assembly: then children is empty and the push creates/updates just
    # that one product (no BoM).
    is_part: bool = False
    warnings: List[str] = field(default_factory=list)


@dataclass
class SelectionResult:
    selected_nodes: List[ComponentNode] = field(default_factory=list)
    selected_top_level_bom_lines: List[dict] = field(default_factory=list)
    excluded_nodes: List[ComponentNode] = field(default_factory=list)


@dataclass
class OdooPushResult:
    success: bool
    bom_id: Optional[int] = None
    created_products: int = 0
    updated_products: int = 0
    skipped_products: int = 0
    total_boms_created: int = 0
    # product.template id of the top-level document (useful for a single
    # part push, where there is no BoM to open)
    root_product_tmpl_id: Optional[int] = None
    images_synced: int = 0
    attachments_synced: int = 0
    errors: List[str] = field(default_factory=list)
    # Things that were sent but need attention (bad values skipped, Odoo
    # changed a code...). Not failures - shown separately from ``errors``.
    warnings: List[str] = field(default_factory=list)
    # Records referenced by name that don't exist in Odoo, e.g.
    # {"kind": "vendor", "name": "Emile Maurin", "part": "71004W20",
    #  "tmpl_id": 123, "vals": {"price": 12.5}}  - the result window can
    # create them afterwards ("Create missing vendors").
    missing: List[dict] = field(default_factory=list)
    # Informational notes, e.g. "Created vendor 'X' in Odoo".
    notes: List[str] = field(default_factory=list)
    # True if the user clicked Cancel partway through. Whatever was
    # already created in Odoo before that point is NOT rolled back - this
    # only means the push stopped early, not that it failed.
    cancelled: bool = False

from __future__ import annotations

import base64
import traceback
import xmlrpc.client
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Set, Tuple

from .attachment_service import replace_record_attachment
from .cad_reader import INV_CONFIG, flatten_nodes
from .config_service import ConfigService
from .field_mapping_service import FieldMappingService
from .rules_engine import apply_rules

# Reference written on the BoMs the connector creates (shown in Odoo as
# "Reference: Inventor Connector"). Only BoMs carrying one of these
# references are replaced on a re-push - BoMs made by hand are left alone.
BOM_REFERENCES = ("Inventor Connector",)
from .image_exporter import load_thumbnail_bytes
from .logger import get_logger
from .mapping_rules import UOM_PATH, material_code_suffix
from .mapping_rules import (MAX_OPERATIONS, OPERATION_PREFIX, RELATIONAL, ConversionError, apply_review_edits,
                            convert_value, bom_line_unit, is_blocked, load_units, parse_number, split_path)
from .models import (
    AppConfig,
    AssemblyDocument,
    ComponentNode,
    OdooPushResult,
    SelectionResult,
)
from .odoo_client import OdooClient


log = get_logger()


# Key used to identify a unique component in the node index. We use
# (path.lower(), configuration.lower()) exactly like the working v3 script.
NodeKey = Tuple[str, str]


def _node_key(path: str, configuration: str) -> NodeKey:
    return ((path or "").strip().lower(), (configuration or "").strip().lower())


def _clean_warning(msg: str) -> str:
    return msg[len("Warning: "):] if msg.startswith("Warning: ") else msg


class OdooSyncService:
    def __init__(
        self,
        config_service: ConfigService,
        mapping_service: Optional[FieldMappingService] = None,
    ):
        self.config_service = config_service
        # Optional: the user-configured CAD-property -> Odoo-field mapping.
        # When absent (e.g. an older caller that hasn't been updated),
        # ensure_product() simply falls back to its built-in defaults.
        self.mapping_service = mapping_service

    # ------------------------------------------------------------------
    # Public entry
    # ------------------------------------------------------------------

    def test_connection(self, config: AppConfig) -> OdooClient:
        return OdooClient(config, self.config_service)

    def push_selected_bom(
        self,
        config: AppConfig,
        assembly: AssemblyDocument,
        selection: Optional[SelectionResult] = None,
        cad_app=None,
        progress_cb: Optional[Callable[[str, int, int], None]] = None,
        bom_type: str = "normal",
        attachment_keys: Optional[Set[NodeKey]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        review_edits: Optional[Dict[NodeKey, Dict[str, str]]] = None,
    ) -> OdooPushResult:
        """Push the entire assembly hierarchy to Odoo as a multilevel BOM.

        For every unique sub-assembly encountered in the Inventor tree
        a separate ``mrp.bom`` record is created so Odoo's manufacturing
        module mirrors the Inventor structure. Every unique product
        gets its thumbnail synced (if available).

        Attaching the source ``.ipt``/``.iam`` file to a product (and
        to the BOM built from it) is opt-in per node: only nodes whose key
        - ``(path.lower(), configuration.lower())``, same as this module's
        ``NodeKey`` - appears in ``attachment_keys`` get the file attached.
        This is populated from the checkboxes ticked in the review screen's
        parts tree; leave it ``None``/empty and nothing gets attached.

        Parameters
        ----------
        config          - Odoo credentials + settings (see AppConfig)
        assembly        - AssemblyDocument from the CAD reader
        selection       - legacy parameter, ignored (we push everything)
        cad_app         - live Inventor COM Application (optional, used
                          only as the last thumbnail fallback)
        progress_cb     - called with ``(status_text, current_step, total_steps)``.
                          ``total_steps`` is 0 while we are still determining
                          how much work there is (indeterminate progress bar),
                          and a positive integer for the main push loop.
        bom_type        - Odoo mrp.bom type, usually "normal"
        attachment_keys - set of NodeKey for which the CAD source file
                          should be uploaded as an attachment (see above)
        cancel_check    - optional callable polled between products and
                          between BOMs; if it returns True the push stops
                          early. Nothing already sent to Odoo is rolled
                          back - the result is just marked ``cancelled``
                          and reports whatever was created up to that point.
        """
        attachment_keys = attachment_keys or set()

        def cancelled_now() -> bool:
            try:
                return bool(cancel_check and cancel_check())
            except Exception:
                return False

        # Running counter used by the report() helper below.
        counter = {"current": 0, "total": 0}

        def report(text: str, advance: int = 0):
            """Log and notify the UI. If ``advance`` is truthy, bump the
            completion counter BEFORE emitting so the progress bar
            matches "Step N of M" in the status text.
            """
            if advance:
                counter["current"] += advance
            log.info("push: %s", text)
            if progress_cb is not None:
                try:
                    progress_cb(text, counter["current"], counter["total"])
                except Exception:
                    pass

        try:
            report("Connecting to Odoo...")
            odoo = self.test_connection(config)
            uom_id = self.get_uom_id(odoo)
            # Load the mapping and the Odoo field metadata ONCE per push
            # (was re-read from disk for every product).
            self._begin_push(odoo)

            report("Indexing assembly tree...")
            root_key, node_index = self._build_node_index(assembly)
            log.info("push: %d unique nodes indexed", len(node_index))
            self._apply_rules(node_index)
            self._apply_review_edits(node_index, review_edits)

            # Now that we know the shape of the work, initialise the
            # progress counter. Each product is 1 step and each BOM is
            # 1 step.
            nodes_total = len(node_index)
            assembly_keys: List[NodeKey] = [
                k for k, e in node_index.items() if e["direct_children"]
            ]
            # Root first matches the v3 script.
            assembly_keys.sort(key=lambda k: 0 if k == root_key else 1)
            assemblies_total = len(assembly_keys)

            counter["total"] = nodes_total + assemblies_total
            counter["current"] = 0
            report(
                f"Preparing {nodes_total} products and {assemblies_total} BOMs..."
            )

            created = 0
            updated = 0
            images_synced = 0
            attachments_synced = 0
            skipped = 0
            errors: List[str] = []
            cancelled_flag = False

            # ---- Bulk-prefetch existing products, so Pass 1 below does a
            # small constant number of round trips instead of up to 2 per
            # part. Every individual create/write/image/attachment call
            # below is unchanged - this only feeds ensure_product a
            # ready-made lookup table instead of it querying Odoo one part
            # at a time. If either prefetch fails for any reason, it's set
            # to None and ensure_product falls back to its original
            # per-part lookups automatically - never a hard failure.
            report("Looking up existing products in Odoo...")
            # Match on the Internal Reference the push will actually WRITE
            # (a mapped default_code property wins over the Part No), so
            # the next push finds the product again instead of duplicating.
            part_numbers = sorted(
                {
                    self._effective_code(entry["line"])
                    for entry in node_index.values()
                    if self._effective_code(entry["line"])
                }
            )
            try:
                existing_by_code = self._prefetch_existing_templates(odoo, part_numbers)
            except Exception as exc:
                log.warning(
                    "bulk product lookup failed, falling back to per-part lookups: %s", exc
                )
                existing_by_code = None

            variant_by_tmpl: Optional[Dict[int, int]] = None
            if existing_by_code:
                try:
                    variant_by_tmpl = self._prefetch_variants_by_tmpl(
                        odoo, [row["id"] for row in existing_by_code.values()]
                    )
                except Exception as exc:
                    log.warning(
                        "bulk variant lookup failed, falling back to per-part lookups: %s", exc
                    )
                    variant_by_tmpl = None

            # ---- Pass 1: ensure every product exists, sync images ----
            material_lines: Dict[NodeKey, dict] = {}
            operation_lines: Dict[NodeKey, List[dict]] = {}
            product_cache: Dict[NodeKey, Tuple[int, int]] = {}
            image_cache: Dict[NodeKey, Tuple[Optional[bytes], str]] = {}

            for i, (key, entry) in enumerate(node_index.items(), start=1):
                if cancelled_now():
                    cancelled_flag = True
                    report("Push cancelled - stopping before further products are created.")
                    break
                line = entry["line"]
                report(
                    f"Product {i}/{nodes_total}: [{line['part_number']}] "
                    f"{line['description'] or ''}"
                )

                # One product failing to create/update in Odoo (bad data,
                # duplicate default_code, transient network issue, etc.)
                # must not abort the whole push - skip it, record why, and
                # keep going so the rest of the BOM still gets created.
                try:
                    product_id, tmpl_id, was_created = self.ensure_product(
                        odoo, line, existing_by_code=existing_by_code, variant_by_tmpl=variant_by_tmpl
                    )
                except Exception as exc:
                    log.warning(
                        "could not create/update product [%s]: %s",
                        line.get("part_number"), exc,
                    )
                    errors.append(f"Product [{line.get('part_number')}] skipped: {exc}")
                    skipped += 1
                    report(
                        f"Product {i}/{nodes_total} FAILED: [{line['part_number']}] - skipped",
                        advance=1,
                    )
                    continue

                product_cache[key] = (product_id, tmpl_id)
                if was_created:
                    created += 1
                else:
                    updated += 1

                # Raw material (Bill of Materials › Component / Quantity / UoM)
                # -> one component line on this product's BoM (Pass 2).
                # Only PARTS get it; a material on an assembly is ignored
                # unless the option "assembly_material" is set to "add".
                is_assembly_node = bool(entry["direct_children"])
                try:
                    mat = None
                    if not is_assembly_node or self._assembly_material_mode == "add":
                        mat = self._material_line(odoo, line, self._effective_code(line), tmpl_id, key)
                    elif self._has_material_value(line):
                        log.info("raw material on assembly [%s] ignored (assembly_material=ignore)",
                                 line.get("part_number"))
                    if mat:
                        material_lines[key] = mat
                except Exception as exc:
                    log.warning("raw material failed for [%s]: %s", line.get("part_number"), exc)
                    self._push_warnings.append(
                        f"Warning: [{line.get('part_number')}] raw material not added: {exc}")

                # BoM operations (BoM Operation N › Work center / Name /
                # Duration) -> the Operations tab of this product's BoM.
                # Parts AND assemblies can have them.
                try:
                    ops = self._operation_lines(odoo, line, self._effective_code(line), tmpl_id, key)
                    if ops:
                        operation_lines[key] = ops
                except Exception as exc:
                    log.warning("operations failed for [%s]: %s", line.get("part_number"), exc)
                    self._push_warnings.append(
                        f"Warning: [{line.get('part_number')}] operations not added: {exc}")

                # Sync product thumbnail image (best effort - never fails
                # the overall push).
                try:
                    if self._sync_product_image(
                        odoo,
                        cad_app,
                        tmpl_id,
                        product_id,
                        entry["source_path"],
                        key,
                        image_cache,
                    ):
                        images_synced += 1
                except Exception as exc:
                    log.warning(
                        "image sync failed for [%s]: %s", line["part_number"], exc
                    )

                # Attach the Inventor source file (.ipt/.iam) to
                # the product itself - not just to the mrp.bom - so every
                # product record carries its own CAD file. Opt-in per
                # node (ticked in the review screen's tree) and best
                # effort - never fails the overall push.
                if key in attachment_keys:
                    try:
                        source_path = entry["source_path"]
                        if source_path and replace_record_attachment(
                            odoo,
                            "product.template",
                            tmpl_id,
                            source_path,
                            "Inventor source file",
                        ):
                            attachments_synced += 1
                    except Exception as exc:
                        log.warning(
                            "product attachment failed for [%s]: %s", line["part_number"], exc
                        )

                # Advance the bar once this product (and its image) is
                # fully handled.
                report(
                    f"Product {i}/{nodes_total} done: [{line['part_number']}]",
                    advance=1,
                )

            # ---- Pass 2: create one mrp.bom per assembly node ----
            bom_ids: Dict[NodeKey, int] = {}
            if cancelled_flag:
                # Already cancelled during Pass 1 - the products created so
                # far stay in Odoo (no rollback), but we don't start
                # building any BOMs from a partial product set.
                pass
            else:
                for j, key in enumerate(assembly_keys, start=1):
                    if cancelled_now():
                        cancelled_flag = True
                        report("Push cancelled - stopping before further BOMs are created.")
                        break
                    entry = node_index[key]
                    part_number = entry["line"]["part_number"]

                    # If this assembly's own product failed in Pass 1, we have
                    # nowhere to attach a BOM - skip it instead of a KeyError.
                    if key not in product_cache:
                        log.warning(
                            "skipping BOM for [%s]: its product was not created", part_number
                        )
                        errors.append(f"BOM [{part_number}] skipped: product was not created")
                        skipped += 1
                        report(f"BOM {j}/{assemblies_total} skipped: [{part_number}]", advance=1)
                        continue

                    product_id, tmpl_id = product_cache[key]

                    report(
                        f"BOM {j}/{assemblies_total}: [{part_number}] "
                        f"({len(entry['direct_children'])} lines)"
                    )

                    self.delete_previous_bom(odoo, tmpl_id)

                    bom_line_vals = []
                    for child_key, qty in entry["direct_children"].items():
                        # Same idea: a child whose product failed in Pass 1
                        # just gets left out of the BOM line list rather than
                        # crashing the whole push.
                        if child_key not in product_cache:
                            child_part_number = node_index.get(child_key, {}).get("line", {}).get("part_number", "?")
                            log.warning(
                                "skipping BOM line for [%s]: product was not created", child_part_number
                            )
                            errors.append(
                                f"BOM line [{child_part_number}] under [{part_number}] skipped: product was not created"
                            )
                            skipped += 1
                            continue
                        child_product_id, _ = product_cache[child_key]
                        bom_line_vals.append(
                            {
                                "product_id": child_product_id,
                                "product_qty": qty,
                                "product_uom_id": uom_id,
                            }
                        )

                    if key in material_lines:
                        bom_line_vals.append(material_lines[key])

                    bom_id = self._create_bom(odoo, tmpl_id, uom_id, bom_type, bom_line_vals,
                                              operations=operation_lines.get(key))
                    bom_ids[key] = bom_id
                    log.info(
                        "push: created mrp.bom id=%s for [%s]", bom_id, part_number
                    )

                    # Attach the source file to this BOM. Opt-in per node
                    # (ticked in the review screen's tree) and best effort.
                    source_path = entry["source_path"]
                    if key in attachment_keys and source_path:
                        try:
                            if replace_record_attachment(
                                odoo,
                                "mrp.bom",
                                bom_id,
                                source_path,
                                "Inventor source file",
                            ):
                                attachments_synced += 1
                        except Exception as exc:
                            log.warning(
                                "attachment failed for BOM %s [%s]: %s",
                                bom_id,
                                part_number,
                                exc,
                            )

                    report(
                        f"BOM {j}/{assemblies_total} done: [{part_number}]",
                        advance=1,
                    )

            # Parts (no children) with a raw material and/or operations get
            # their own small BoM: "this part  ←  material  qty  uom" plus its
            # Operations tab. Replaced on every push like the assembly BoMs
            # (origin "Inventor Connector").
            if not cancelled_flag:
                part_keys = list(material_lines) + [k for k in operation_lines if k not in material_lines]
                for key in part_keys:
                    if key in bom_ids or node_index[key]["direct_children"] or key not in product_cache:
                        continue
                    if cancelled_now():
                        cancelled_flag = True
                        break
                    _pid, tmpl_id = product_cache[key]
                    part_number = node_index[key]["line"]["part_number"]
                    mat = material_lines.get(key)
                    try:
                        self.delete_previous_bom(odoo, tmpl_id)
                        bom_ids[key] = self._create_bom(odoo, tmpl_id, uom_id, bom_type,
                                                        [mat] if mat else [],
                                                        operations=operation_lines.get(key))
                        report(f"Raw-material BoM done: [{part_number}]")
                    except Exception as exc:
                        log.warning("raw-material BoM failed for [%s]: %s", part_number, exc)
                        errors.append(f"BOM [{part_number}] (raw material) skipped: {exc}")
            # Let the result window add skipped material lines / operations
            # to these BoMs.
            for item in self._missing:
                if item.get("kind") in ("material", "workcenter"):
                    item["bom_id"] = bom_ids.get(item.get("node"))
                    item["uom_header"] = uom_id
                    item["bom_type"] = bom_type

            # Make sure the bar lands on 100% at the end (unless cancelled -
            # leave the bar where it was so it doesn't misleadingly jump to
            # "done").
            if not cancelled_flag:
                counter["current"] = counter["total"]
                report("Push complete.")

            # Values that were NOT written (bad mapped values, Odoo changing
            # the Internal Reference...) are warnings, kept apart from real
            # errors; missing vendors/categories are listed so the result
            # window can offer to create them.

            # The push only truly fails if the root assembly itself never
            # got a BOM. Individual skipped parts/lines are reported as
            # warnings in `errors` but do not block the rest of the BOM
            # from being created. A cancelled push is never reported as a
            # plain success, even if the root BOM happened to be created
            # before Cancel was clicked.
            root_bom_id = bom_ids.get(root_key)
            root_tmpl_id = product_cache.get(root_key, (None, None))[1]
            if getattr(assembly, "is_part", False):
                # Single part: success = its product was created/updated.
                ok = root_tmpl_id is not None
            else:
                ok = root_bom_id is not None
            return OdooPushResult(
                success=ok and not cancelled_flag,
                root_product_tmpl_id=root_tmpl_id,
                bom_id=root_bom_id,
                created_products=created,
                updated_products=updated,
                skipped_products=skipped,
                total_boms_created=len(bom_ids),
                images_synced=images_synced,
                attachments_synced=attachments_synced,
                errors=errors,
                warnings=list(self._push_warnings),
                missing=list(self._missing),
                notes=list(self._notes),
                cancelled=cancelled_flag,
            )

        except Exception as exc:
            log.exception("push failed: %s", exc)
            return OdooPushResult(
                success=False,
                errors=[f"{exc}\n{traceback.format_exc()}"],
            )

    # ------------------------------------------------------------------
    # Index builder
    # ------------------------------------------------------------------

    def _apply_rules(self, node_index: Dict[NodeKey, dict]) -> None:
        """Rules tab: per part, the first matching rule decides the value of
        each field it targets (see rules_engine.apply_rules). Conditions are
        tested on the Inventor values; review edits are applied after this
        and still win."""
        rules = getattr(self, "_push_rules", None) or []
        if not rules:
            return
        extra: Dict[str, str] = {}
        hits: Dict[str, int] = {}
        for key, entry in node_index.items():
            line = entry["line"]
            res = apply_rules(line.get("raw_props") or {}, self._push_mapping, rules,
                              is_assembly=bool(entry.get("is_assembly")))
            if not res.applied:
                continue
            line["raw_props"] = res.props
            # Remember which fields a rule set (a rule's unit is only used when
            # the raw material has to be created - see _material_line).
            line["rule_fields"] = dict(res.applied)
            for prop, fname in res.mapping.items():
                if prop not in self._push_mapping:
                    extra[prop] = fname
            for name in set(res.applied.values()):
                hits[name] = hits.get(name, 0) + 1
            for w in res.warnings:
                self._push_warnings.append(f"Warning: [{line.get('part_number')}] {w}")
            log.info("push: rules for [%s]: %s", line.get("part_number"), res.applied)
        self._push_mapping.update(extra)
        for name, n in hits.items():
            self._notes.append(f"Rule “{name}” applied to {n} product{'s' if n != 1 else ''}.")

    def _apply_review_edits(self, node_index: Dict[NodeKey, dict],
                            review_edits: Optional[Dict[NodeKey, Dict[str, str]]]) -> None:
        """Values changed on the Review parts screen win over the Inventor
        properties for that part (see mapping_rules.apply_review_edits).
        Fields edited with no mapped property get a synthetic one, added to
        this push's mapping - parts without that edit simply have no value."""
        if not review_edits:
            return
        extra: Dict[str, str] = {}
        edited = 0
        for key, edits in review_edits.items():
            entry = node_index.get(key)
            if entry is None or not edits:
                continue
            line = entry["line"]
            props, merged = apply_review_edits(line.get("raw_props") or {}, self._push_mapping, edits)
            line["raw_props"] = props
            for fname in edits:
                (line.get("rule_fields") or {}).pop(fname, None)   # typed value wins over the rule
            for prop, fname in merged.items():
                if prop not in self._push_mapping:
                    extra[prop] = fname
            edited += 1
            log.info("push: review edits for [%s]: %s", line.get("part_number"), edits)
        self._push_mapping.update(extra)
        if edited:
            self._notes.append(f"{edited} part{'s' if edited != 1 else ''} sent with values edited in the review.")

    def _build_node_index(
        self, assembly: AssemblyDocument
    ) -> Tuple[NodeKey, Dict[NodeKey, dict]]:
        """Walk the assembly tree and return (root_key, node_index)."""
        index: Dict[NodeKey, dict] = {}

        # Root (AssemblyDocument) goes in first.
        root_key = _node_key(assembly.full_path, assembly.configuration)
        index[root_key] = {
            "line": self._assembly_to_line(assembly),
            "direct_children": self._aggregate_direct_children(assembly.children),
            "source_path": assembly.full_path,
            "is_root": True,
            "is_assembly": True,
        }

        # Every unique component encountered in the tree.
        for node in flatten_nodes(assembly.children):
            key = _node_key(node.path, node.configuration)
            if key in index:
                continue
            index[key] = {
                "line": self._component_to_line(node),
                "direct_children": self._aggregate_direct_children(node.children),
                "source_path": node.path,
                "is_root": False,
                "is_assembly": node.is_assembly,
            }

        return root_key, index

    def _aggregate_direct_children(
        self, children: List[ComponentNode]
    ) -> Dict[NodeKey, float]:
        """Group ComponentNode children by (path, config), summing qty."""
        out: Dict[NodeKey, float] = defaultdict(float)
        for child in children:
            key = _node_key(child.path, child.configuration)
            out[key] += float(child.qty or 1.0)
        return dict(out)

    def _assembly_to_line(self, assembly: AssemblyDocument) -> dict:
        props = assembly.properties or {}
        return {
            "part_number": assembly.part_number,
            "description": assembly.description,
            "revision": props.get(INV_CONFIG["prop_revision"], "").strip() if props else "",
            "material": props.get(INV_CONFIG["prop_material"], "").strip() if props else "",
            "cost": props.get(INV_CONFIG["prop_cost"], "").strip() if props else "",
            "uom": props.get(INV_CONFIG["prop_uom"], "").strip() if props else "",
            "vendor": props.get(INV_CONFIG["prop_vendor"], "").strip() if props else "",
            "status": props.get(INV_CONFIG["prop_status"], "").strip() if props else "",
            "project": props.get(INV_CONFIG["prop_project"], "").strip() if props else "",
            "date_completed": props.get(INV_CONFIG["prop_date_completed"], "").strip() if props else "",
            "filename": assembly.filename,
            "path": assembly.full_path,
            # Every custom property on the file, unfiltered - this is what
            # the user-configured field mapping is applied against.
            "raw_props": dict(props),
        }

    def _component_to_line(self, node: ComponentNode) -> dict:
        return {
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
            "filename": node.filename,
            "path": node.path,
            "raw_props": dict(node.raw_props),
        }

    # ------------------------------------------------------------------
    # Product / BOM helpers (same behaviour as v3)
    # ------------------------------------------------------------------

    def _storable_type_vals(self, odoo: OdooClient) -> dict:
        """Field(s) needed to make every product a tracked/storable
        product - i.e. the "Track Inventory" checkbox ends up checked -
        compatible across Odoo versions.

        Odoo 18+ split this out: `type` stays 'consu' ("Goods") and a
        separate boolean field `is_storable` (labelled "Track Inventory"
        on the product form) controls whether stock is tracked. It
        defaults to False, so it must be set explicitly here or every
        product silently comes in as non-tracked.

        Older Odoo has no `is_storable` field at all; there, 'product'
        was itself the storable type value (as opposed to 'consu' for a
        non-tracked Consumable), so that's used instead.
        """
        if odoo.has_field("product.template", "is_storable"):
            return {"type": "consu", "is_storable": True}
        return {"type": "product"}

    def ensure_product(
        self,
        odoo: OdooClient,
        line: dict,
        existing_by_code: Optional[Dict[str, dict]] = None,
        variant_by_tmpl: Optional[Dict[int, int]] = None,
    ) -> Tuple[int, int, bool]:
        """Create-or-update the product.template (and return its default
        product.product variant id) for a single BOM line.

        ``existing_by_code`` / ``variant_by_tmpl``, when provided, are the
        bulk-prefetched lookup tables built once per push (see
        ``_prefetch_existing_templates`` / ``_prefetch_variants_by_tmpl``)
        so this doesn't need its own search_read for every single part.
        Passing ``None`` for either (the default) reproduces the original
        behaviour exactly - one live lookup per call - so this method
        still works correctly if ever called without prefetching.
        """
        if not hasattr(self, "_push_mapping"):
            self._begin_push(odoo)  # called outside push_selected_bom
        part_number = self._effective_code(line)
        if not part_number:
            raise RuntimeError(
                "No Internal Reference: the part has no Part No / file name value, "
                "so it cannot be matched in Odoo.")
        if existing_by_code is not None:
            match = existing_by_code.get(part_number)
            results = [match] if match else []
        else:
            results = odoo.search_read(
                "product.template",
                [("default_code", "=", part_number)],
                ["id", "name", "default_code", "active"],
                limit=1,
                include_archived=True,
                order="active desc, id",
            )

        if results and results[0].get("active") is False:
            raise RuntimeError(
                f"Product exists in Odoo (template {results[0]['id']}) but is ARCHIVED. "
                "Unarchive it in Odoo (Products > Filters > Archived) and push again.")

        vals = {
            "name": line["description"] or part_number,
            "default_code": part_number,
            "purchase_ok": True,
            "sale_ok": True,
        }
        vals.update(self._storable_type_vals(odoo))
        # NOTE: Revision is no longer written to `barcode` by default.
        # Barcode must be unique per product in Odoo, and revisions such as
        # "0" / "1" repeat across parts, so the 2nd part with revision "0"
        # was rejected ("barcode already assigned"). Map Revision to a
        # field like `version` on the Field mapping page instead.
        # No default Cost: map a property to Cost on the Field mapping page
        # if it should be written.

        # Apply the user's saved CAD-property -> Odoo-field mapping on top
        # of the defaults above. Mapped fields win if they overlap with a
        # default. Blocked fields (active, company_id, type...) are never
        # taken from the mapping.
        mapped_vals = self._build_mapped_vals(odoo, line)
        if "standard_price" in mapped_vals and "list_price" not in mapped_vals:
            # Sales Price = Estimated Cost; Odoo applies taxes on sales documents.
            mapped_vals["list_price"] = mapped_vals["standard_price"]
        vals.update(mapped_vals)
        vals["default_code"] = part_number  # the value we match on next time
        for key in [k for k in vals if k == "active"]:
            vals.pop(key)

        was_created = not bool(results)
        if results:
            tmpl_id = results[0]["id"]
            update = {"name": vals["name"]}
            # Also re-apply on existing products, so anything created
            # before this was added (or by some other tool) gets corrected
            # to a tracked/storable product too, not just new ones.
            for k in ("type", "is_storable"):
                if k in vals:
                    update[k] = vals[k]
            update.update(mapped_vals)
            update.pop("active", None)
            if update:
                odoo.write("product.template", tmpl_id, update)
        else:
            tmpl_id = odoo.create("product.template", vals)
            if isinstance(tmpl_id, list):  # create([vals]) style servers
                tmpl_id = tmpl_id[0]

        self._verify_saved_product(odoo, tmpl_id, part_number, was_created)

        # Vendor line(s) (Vendors › …). Never fails the product itself.
        try:
            self._sync_lines(odoo, tmpl_id, line, part_number)
        except Exception as exc:
            log.warning("vendor sync failed for [%s]: %s", part_number, exc)
            self._push_warnings.append(f"Warning: [{part_number}] vendor not updated: {exc}")

        # Resolve the product.product variant id. A prefetched hit avoids
        # yet another round trip for products that already existed; a
        # newly-created product (or any miss) falls back to a direct
        # lookup that also sees archived variants, so the error can say
        # WHY there is no usable variant instead of "not found".
        product_id = variant_by_tmpl.get(tmpl_id) if variant_by_tmpl is not None else None
        if product_id is None:
            variants = odoo.search_read(
                "product.product",
                [("product_tmpl_id", "=", tmpl_id)],
                ["id", "active"],
                limit=1,
                include_archived=True,
                order="active desc, id",
            )
            if not variants:
                raise RuntimeError(
                    f"Odoo has no variant for template {tmpl_id}. Check the product's "
                    "attributes (variant creation 'Dynamically'/'Never') or custom modules "
                    "on this database.")
            if not variants[0].get("active", True):
                raise RuntimeError(
                    f"The product variant of template {tmpl_id} is ARCHIVED in Odoo. "
                    "Unarchive the product and push again.")
            product_id = variants[0]["id"]
        return product_id, tmpl_id, was_created

    def _verify_saved_product(self, odoo: OdooClient, tmpl_id: int, code: str,
                              was_created: bool) -> None:
        """Read back what Odoo stored. Catches server-side rules
        (automated actions / custom modules) that archive new products or
        replace the Internal Reference - both make the next push unable to
        find the product and create duplicates."""
        try:
            rows = odoo.read("product.template", tmpl_id, ["active", "default_code"])
        except Exception as exc:  # never fail the push on the check itself
            log.warning("could not verify product %s: %s", tmpl_id, exc)
            return
        if not rows:
            raise RuntimeError(f"Product template {tmpl_id} could not be read back from Odoo.")
        row = rows[0]
        if row.get("active") is False:
            raise RuntimeError(
                f"Odoo saved product [{code}] (template {tmpl_id}) as ARCHIVED"
                + (" right after creating it" if was_created else "")
                + ". The connector no longer sends 'Active', so an automated action or "
                "custom module on this database is archiving products.")
        stored = row.get("default_code") or ""
        if stored != code:
            self._push_warnings.append(
                f"Warning: Odoo replaced Internal Reference [{code}] with [{stored}] on "
                f"template {tmpl_id} (custom coding rule on the database?). The next push "
                "cannot match this product and will create a new one.")

    def _prefetch_existing_templates(
        self, odoo: OdooClient, part_numbers: List[str]
    ) -> Dict[str, dict]:
        """Look up every already-existing product.template in ONE
        search_read instead of one per part - a large assembly can have
        hundreds of unique parts, and each round trip adds real latency
        over a remote/tunneled Odoo connection (e.g. ngrok).

        Returns ``{default_code: {"id": tmpl_id, "name": ..., ...}}``.
        Raises on failure (the caller catches this and falls back to
        per-part lookups) rather than swallowing errors here, so "prefetch
        didn't run" and "prefetch ran and found nothing" stay distinguishable.

        NOTE: if more than one product.template shares the same
        default_code (not normally expected, but Odoo doesn't enforce
        uniqueness on it), the lowest id is kept, for a deterministic
        result. The original per-part lookup used ``limit=1`` with no
        explicit order, i.e. whatever Odoo's default ordering returned -
        so this is a deliberate, minor behaviour tightening for that edge
        case, not an exact byte-for-byte match of the old (effectively
        arbitrary) tie-break.
        """
        if not part_numbers:
            return {}
        results = odoo.search_read(
            "product.template",
            [("default_code", "in", part_numbers)],
            ["id", "name", "default_code", "active"],
            include_archived=True,
        )
        by_code: Dict[str, dict] = {}
        for row in results:
            code = row.get("default_code")
            if not code:
                continue
            # Prefer an active product; among equals keep the lowest id.
            rank = (not row.get("active", True), row["id"])
            cur = by_code.get(code)
            if cur is None or rank < (not cur.get("active", True), cur["id"]):
                by_code[code] = row
        return by_code

    def _prefetch_variants_by_tmpl(
        self, odoo: OdooClient, tmpl_ids: List[int]
    ) -> Dict[int, int]:
        """Look up the product.product variant id for every given
        product.template id in ONE search_read. Returns
        ``{tmpl_id: product_id}``.

        If a template happens to have more than one variant (only
        possible when product attributes/variants are configured on it),
        the lowest product.product id is kept - same reasoning as the
        default_code tie-break above; the original per-part lookup used
        ``limit=1`` with no explicit order.
        """
        if not tmpl_ids:
            return {}
        # Active variants only: an archived variant is left out here so
        # ensure_product's direct lookup reports it clearly.
        results = odoo.search_read(
            "product.product",
            [("product_tmpl_id", "in", tmpl_ids)],
            ["id", "product_tmpl_id"],
        )
        by_tmpl: Dict[int, int] = {}
        for row in results:
            tmpl_id = row.get("product_tmpl_id")
            # search_read on a many2one returns [id, display_name]
            if isinstance(tmpl_id, (list, tuple)):
                tmpl_id = tmpl_id[0]
            if tmpl_id is None:
                continue
            if tmpl_id not in by_tmpl or row["id"] < by_tmpl[tmpl_id]:
                by_tmpl[tmpl_id] = row["id"]
        return by_tmpl

    def delete_previous_bom(self, odoo: OdooClient, product_tmpl_id: int) -> None:
        """Remove any existing BOMs for this product template before we
        create a new one, so the push is idempotent.
        """
        domain = [("product_tmpl_id", "=", product_tmpl_id)]
        # Only BoMs this connector made (BOM_REFERENCES) are replaced, so a
        # re-push doesn't add a second BoM and hand-made BoMs stay.
        if odoo.has_field("mrp.bom", "origin"):
            domain.append(("origin", "in", list(BOM_REFERENCES)))
        elif odoo.has_field("mrp.bom", "code"):
            domain.append(("code", "in", list(BOM_REFERENCES)))
        bom_ids = odoo.search("mrp.bom", domain)
        if not bom_ids:
            return
        try:
            odoo.unlink("mrp.bom", bom_ids)
        except xmlrpc.client.Fault as exc:
            # Odoo refuses to delete a BoM that is still referenced (e.g. by a
            # manufacturing order, or "Another model is using the record" on
            # mrp.bom.line). Before, the part's new raw-material BoM was then
            # never created (log 23 Nov: 5 parts, 4 pushes). Archive the old
            # one instead - Odoo's own suggestion - and create the new one.
            log.info("could not delete old BoM(s) %s of template %s (%s) - archiving them instead",
                     bom_ids, product_tmpl_id, str(exc).splitlines()[0][:160])
            odoo.write("mrp.bom", bom_ids, {"active": False})

    def get_uom_id(self, odoo: OdooClient) -> int:
        try:
            result = odoo.search_read(
                "uom.uom",
                [("name", "in", ["Units", "Unit", "pcs", "Pcs", "each", "Each"])],
                ["id", "name"],
                limit=1,
            )
        except xmlrpc.client.Fault as exc:
            raise RuntimeError(f"Could not load UoM model from Odoo: {exc}") from exc
        if result:
            return result[0]["id"]
        fallback = odoo.search_read("uom.uom", [], ["id"], limit=1)
        if fallback:
            return fallback[0]["id"]
        raise RuntimeError("No unit of measure was found in Odoo.")

    # ------------------------------------------------------------------
    # Image sync
    # ------------------------------------------------------------------

    def _sync_product_image(
        self,
        odoo: OdooClient,
        cad_app,
        tmpl_id: int,
        product_id: int,
        source_path: str,
        cache_key: NodeKey,
        image_cache: Dict[NodeKey, Tuple[Optional[bytes], str]],
    ) -> bool:
        if not source_path:
            return False
        if cache_key not in image_cache:
            image_cache[cache_key] = load_thumbnail_bytes(cad_app, source_path)
        image_bytes, image_source = image_cache[cache_key]
        if not image_bytes:
            return False

        image_b64 = base64.b64encode(image_bytes).decode("ascii")
        image_vals = {"image_1920": image_b64}

        wrote_any = False
        if odoo.has_field("product.template", "image_1920"):
            odoo.write("product.template", tmpl_id, image_vals)
            wrote_any = True
        if product_id and odoo.has_field("product.product", "image_1920"):
            odoo.write("product.product", product_id, image_vals)
            wrote_any = True
        if wrote_any:
            log.info(
                "image synced for tmpl_id=%s (source=%s)", tmpl_id, image_source
            )
        return wrote_any

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------

    def _parse_cost(self, value: str):
        text = str(value or "").strip()
        if not text:
            return None
        # Handles "10,50" (decimal comma) as well as "1,234.50" and units.
        # The old version stripped every comma, so "10,50" became 1050.
        try:
            return parse_number(text)
        except ConversionError:
            return None

    # ------------------------------------------------------------------
    # User-configured field mapping
    # ------------------------------------------------------------------

    def _begin_push(self, odoo: OdooClient) -> None:
        """Per-push state: the saved mapping, the Odoo metadata of the
        mapped fields, and warnings collected while pushing."""
        self._push_warnings: List[str] = []
        self._lookup_cache: Dict[Tuple[str, str], Optional[int]] = {}
        self.vendors_synced = 0
        self._missing: List[dict] = []
        self._notes: List[str] = []
        options = {}
        if self.mapping_service is not None and hasattr(self.mapping_service, "load_options"):
            try:
                options = self.mapping_service.load_options()
            except Exception as exc:
                log.warning("could not load connector options: %s", exc)
        self._missing_vendor_mode = options.get("missing_vendor", "warn")
        self._missing_material_mode = options.get("missing_material", "warn")
        self._missing_workcenter_mode = options.get("missing_workcenter", "warn")
        self._missing_category_mode = options.get("missing_category", "create")
        # "ignore" (default): only parts get the raw-material BoM line.
        # "add": an assembly's own material is added to its BoM as well.
        self._assembly_material_mode = options.get("assembly_material", "ignore")
        self._push_options = options
        self._workcenter_cache = {}
        # Raw materials are looked up again on every push: a product
        # created by an earlier push may have been deleted in Odoo since.
        self.__dict__["_material_cache"] = {}
        self._work_orders_checked = False
        mapping: Dict[str, str] = {}
        if self.mapping_service is not None:
            try:
                mapping = self.mapping_service.load_mapping()
            except Exception as exc:
                log.warning("could not load field mapping: %s", exc)
        # Unit chosen per mapping row (Field mapping page > Unit column).
        self._units = load_units(options, mapping)
        self._also_fill = options.get("also_fill") or {}
        dropped = {p: f for p, f in mapping.items() if f and is_blocked(f)}
        for prop, fname in dropped.items():
            msg = (f"Warning: mapping '{prop}' -> '{fname}' was ignored - that field "
                   "cannot be set from Inventor. Fix it on the Field mapping page.")
            log.warning(msg)
            self._push_warnings.append(msg)
        self._push_mapping = {p: f for p, f in mapping.items() if f and p not in dropped}
        # Conditional rules (Rules tab), applied per part before review edits.
        self._push_rules = []
        if self.mapping_service is not None and hasattr(self.mapping_service, "load_rules"):
            try:
                self._push_rules = [r for r in self.mapping_service.load_rules() if r.enabled]
            except Exception as exc:
                log.warning("could not load rules: %s", exc)
        try:
            self._push_fields = (odoo.list_writable_fields("product.template")
                                 if (self._push_mapping or self._push_rules) else {})
        except Exception as exc:
            log.warning("could not load Odoo field metadata: %s", exc)
            self._push_fields = {}

    def _effective_code(self, line: dict) -> str:
        """Internal Reference the push writes for this line: a mapped
        default_code property wins, otherwise the Part No."""
        for prop, fname in (getattr(self, "_push_mapping", None) or {}).items():
            if fname == "default_code":
                value = str((line.get("raw_props") or {}).get(prop) or "").strip()
                if value:
                    return value
        return (line.get("part_number") or "").strip()

    def _build_mapped_vals(self, odoo: OdooClient, line: dict) -> Dict[str, object]:
        """Turn the saved CAD-property -> Odoo-field mapping into a
        ``product.template`` vals dict for this one line, converting each
        raw property string to the type Odoo expects for its target field.

        A value that doesn't fit its field is NOT sent (and never turned
        into False/0) - it is skipped and reported as a warning in the
        push result, so one bad value never changes or blocks the product.
        """
        mapping = getattr(self, "_push_mapping", None)
        if mapping is None:
            self._begin_push(odoo)
            mapping = self._push_mapping
        if not mapping:
            return {}

        raw_props = line.get("raw_props") or {}
        code = self._effective_code(line)
        out: Dict[str, object] = {}
        for cad_property, odoo_field in mapping.items():
            if not odoo_field or is_blocked(odoo_field) or split_path(odoo_field)[0]:
                continue  # "seller_ids.x" paths are written by _sync_lines()
            value = raw_props.get(cad_property)
            if value is None or str(value).strip() == "":
                continue
            spec = RELATIONAL.get(odoo_field)
            if spec and spec["kind"] == "lookup":
                cat_name = str(value).strip()
                rec_id = self._lookup(odoo, spec["model"], cat_name)
                if not rec_id and spec["model"] == "product.category" and getattr(self, "_missing_category_mode", "create") == "create":
                    try:
                        rec_id = self.create_category(odoo, cat_name)
                        self._notes.append(f"Created category “{cat_name}” in Odoo.")
                    except Exception as exc:
                        log.warning("could not create category %r for [%s]: %s", cat_name, code, exc)
                        self._push_warnings.append(
                            f"Warning: [{code}] category '{cat_name}' could not be created: {exc}")
                if rec_id:
                    out[odoo_field] = rec_id
                else:
                    self._missing_append({"kind": "category", "name": cat_name, "part": code})
                continue
            meta = self._push_fields.get(odoo_field)
            if meta is None and self._push_fields:
                self._warn_once(
                    f"Warning: '{cad_property}' -> '{odoo_field}' not written: the field "
                    "does not exist or is read-only in this Odoo database.")
                continue
            field_type = (meta or {}).get("type") or odoo.get_field_type("product.template", odoo_field)
            try:
                converted = convert_value(str(value), field_type, (meta or {}).get("selection"))
            except ConversionError as exc:
                self._push_warnings.append(
                    f"Warning: [{code}] '{cad_property}' not written to '{odoo_field}': {exc}")
                continue
            if converted is not None:
                out[odoo_field] = converted
        # Copy a value to extra fields; a field with its own mapped value keeps it.
        for source, targets in (getattr(self, "_also_fill", None) or {}).items():
            if source in out:
                for target in targets:
                    if target in self._push_fields:
                        out.setdefault(target, out[source])
        return out

    # ------------------------------------------------------------------
    # Relational targets: lookups and vendor lines
    # ------------------------------------------------------------------
    def _lookup(self, odoo: OdooClient, model: str, text: str) -> Optional[int]:
        """Find a record by name (case-insensitive exact match). Vendors
        also match on their Reference. Never creates anything."""
        key = (model, text.lower())
        cache = getattr(self, "_lookup_cache", None)
        if cache is None:
            cache = self._lookup_cache = {}
        if key in cache:
            return cache[key]
        if model == "product.category":
            domains = [[("complete_name", "=ilike", text)], [("name", "=ilike", text)]]
        elif model == "res.partner":
            domains = [[("name", "=ilike", text)], [("ref", "=ilike", text)]]
        else:
            domains = [[("name", "=ilike", text)]]
        rec_id = None
        for domain in domains:
            try:
                rows = odoo.search_read(model, domain, ["id"], limit=2)
            except Exception as exc:
                log.warning("lookup %s %r failed: %s", model, text, exc)
                rows = []
            if rows:
                rec_id = rows[0]["id"]
                if len(rows) > 1:
                    self._warn_once(f"Warning: more than one {model} matches '{text}' - the first one "
                                    "was used. Make the name unique in Odoo to be sure.")
                break
        cache[key] = rec_id
        return rec_id

    def _sync_lines(self, odoo: OdooClient, tmpl_id: int, line: dict, code: str) -> None:
        """Write "Vendors › …" mappings as ONE product.supplierinfo line per
        vendor: update the line for that vendor if it exists, else create
        it. Other vendor lines (added by hand in Odoo) are left alone."""
        mapping = getattr(self, "_push_mapping", None) or {}
        raw_props = line.get("raw_props") or {}
        for parent, spec in RELATIONAL.items():
            if spec["kind"] != "line":
                continue
            vals: Dict[str, object] = {}
            key_name = ""
            for prop, path in mapping.items():
                p_parent, sub = split_path(path)
                if p_parent != parent or is_blocked(path):
                    continue
                value = str(raw_props.get(prop) or "").strip()
                if not value:
                    continue
                if sub == spec["key"]:
                    key_name = value
                    continue
                meta = self._push_fields.get(path) or {}
                try:
                    converted = convert_value(value, meta.get("type"), meta.get("selection"))
                except ConversionError as exc:
                    self._push_warnings.append(
                        f"Warning: [{code}] '{prop}' not written to {meta.get('string') or path}: {exc}")
                    continue
                if converted is not None:
                    vals[sub] = converted
            if not key_name:
                if vals:
                    self._push_warnings.append(
                        f"Warning: [{code}] {spec.get('key_label', spec['key']).lower()} details found "
                        f"but no {spec.get('key_label', spec['key']).lower()} name on this part - skipped.")
                continue
            key_id = self._lookup(odoo, spec["key_model"], key_name)
            if not key_id and getattr(self, "_missing_vendor_mode", "warn") == "create":
                key_id = self.create_vendor(odoo, key_name)
                self._notes.append(f"Created vendor “{key_name}” in Odoo.")
            if not key_id:
                self._missing_append({"kind": "vendor", "name": key_name, "part": code,
                                      "tmpl_id": tmpl_id, "vals": dict(vals)})
                continue
            self._write_vendor_line(odoo, tmpl_id, key_id, vals)
            self.vendors_synced = getattr(self, "vendors_synced", 0) + 1

    def _write_vendor_line(self, odoo: OdooClient, tmpl_id: int, partner_id: int, vals: dict) -> None:
        """Update this vendor's line on the product, or create it."""
        existing = odoo.search_read(
            "product.supplierinfo",
            [("product_tmpl_id", "=", tmpl_id), ("partner_id", "=", partner_id)],
            ["id"], limit=1)
        if existing:
            if vals:
                odoo.write("product.supplierinfo", existing[0]["id"], dict(vals))
        else:
            odoo.create("product.supplierinfo", dict(vals, partner_id=partner_id, product_tmpl_id=tmpl_id))

    def create_vendor(self, odoo: OdooClient, name: str) -> int:
        """Create a vendor (company contact) in Odoo and return its id."""
        vals = {"name": name, "is_company": True}
        if odoo.has_field("res.partner", "supplier_rank"):
            vals["supplier_rank"] = 1
        partner_id = odoo.create("res.partner", vals)
        if isinstance(partner_id, list):
            partner_id = partner_id[0]
        cache = getattr(self, "_lookup_cache", None)
        if cache is not None:
            cache[("res.partner", name.lower())] = partner_id
        log.info("created vendor %r (res.partner %s)", name, partner_id)
        return partner_id

    def create_category(self, odoo: OdooClient, name: str) -> int:
        """Create a product.category in Odoo and return its id.

        Slash-separated paths (e.g. "All / Fabricated / Sheet Metal") are
        resolved/created level by level. Plain names without "/" are nested
        under Odoo's "All" category if it exists, otherwise created at top level.
        """
        raw = str(name or "").strip()
        parts = [p.strip() for p in raw.split("/") if p.strip()]
        if not parts:
            raise ValueError("Category name cannot be empty.")

        def unwrap_id(res) -> int:
            return int(res[0] if isinstance(res, list) else res)

        def find_child(part: str, parent_id: Optional[int]) -> Optional[int]:
            domain = [("name", "=ilike", part), ("parent_id", "=", parent_id if parent_id is not None else False)]
            rows = odoo.search_read("product.category", domain, ["id"], limit=1)
            return int(rows[0]["id"]) if rows else None

        parent_id: Optional[int] = None
        if len(parts) > 1:
            for part in parts:
                existing = find_child(part, parent_id)
                if existing is not None:
                    parent_id = existing
                else:
                    vals: Dict[str, object] = {"name": part}
                    if parent_id is not None:
                        vals["parent_id"] = parent_id
                    parent_id = unwrap_id(odoo.create("product.category", vals))
                    log.info("created category %r (product.category %s, parent=%s)", part, parent_id, vals.get("parent_id"))
            cat_id = parent_id
        else:
            leaf = parts[0]
            if leaf.lower() != "all":
                all_id = self._lookup(odoo, "product.category", "All")
                if all_id is None:
                    all_rows = odoo.search_read(
                        "product.category", [("name", "=ilike", "All"), ("parent_id", "=", False)], ["id"], limit=1
                    )
                    all_id = int(all_rows[0]["id"]) if all_rows else None
                parent_id = all_id
            existing = find_child(leaf, parent_id)
            if existing is not None:
                cat_id = existing
            else:
                vals = {"name": leaf}
                if parent_id is not None:
                    vals["parent_id"] = parent_id
                cat_id = unwrap_id(odoo.create("product.category", vals))
                log.info("created category %r (product.category %s, parent=%s)", leaf, cat_id, parent_id)

        cache = getattr(self, "_lookup_cache", None)
        if cache is not None:
            cache[("product.category", raw.lower())] = cat_id
        return int(cat_id)

    def create_missing_vendors(self, config: AppConfig, missing: List[dict]) -> Tuple[int, int, List[str]]:
        """Called from the result window: create the vendors that were not
        found during the push and add the vendor lines that were skipped.
        Returns (vendors created, vendor lines written, errors)."""
        odoo = self.test_connection(config)
        self._lookup_cache = {}
        self._push_warnings = []
        created, lines, errors = 0, 0, []
        ids: Dict[str, int] = {}
        for item in missing:
            if item.get("kind") != "vendor" or not item.get("tmpl_id"):
                continue
            name = item["name"]
            try:
                if name.lower() not in ids:
                    found = self._lookup(odoo, "res.partner", name)   # maybe created meanwhile
                    if not found:
                        found = self.create_vendor(odoo, name)
                        created += 1
                    ids[name.lower()] = found
                self._write_vendor_line(odoo, item["tmpl_id"], ids[name.lower()], item.get("vals") or {})
                lines += 1
            except Exception as exc:
                log.warning("could not create vendor %r: %s", name, exc)
                errors.append(f"{name} ([{item.get('part')}]): {exc}")
        return created, lines, errors

    # ------------------------------------------------------------------
    # Raw materials (Bill of Materials › Component / Quantity / UoM)
    # ------------------------------------------------------------------
    # Name of the unit-of-measure field on mrp.bom / mrp.bom.line: Odoo up
    # to 19 calls it "product_uom_id", Odoo 20 "uom_id". Detected per model
    # (cached by has_field); None = neither exists, so the field is left
    # out and Odoo uses its default (the product's unit).
    _UOM_FIELD_NAMES = ("product_uom_id", "uom_id")

    def _uom_field(self, odoo: OdooClient, model: str) -> Optional[str]:
        for name in self._UOM_FIELD_NAMES:
            if odoo.has_field(model, name):
                return name
        return None

    def _with_uom_field(self, odoo: OdooClient, model: str, vals: dict) -> dict:
        """``vals`` (built with "product_uom_id") with the unit stored under
        the field name this Odoo version uses for ``model``."""
        vals = dict(vals)
        if "product_uom_id" not in vals:
            return vals
        uom = vals.pop("product_uom_id")
        field = self._uom_field(odoo, model)
        if field:
            vals[field] = uom
        return vals

    def _create_bom(self, odoo: OdooClient, tmpl_id: int, uom_id: int, bom_type: str,
                    lines: List[dict], operations: Optional[List[dict]] = None) -> int:
        bom_vals = self._with_uom_field(odoo, "mrp.bom", {
            "product_tmpl_id": tmpl_id,
            "product_qty": 1.0,
            "product_uom_id": uom_id,
            "type": bom_type,
        })
        bom_vals["bom_line_ids"] = [(0, 0, self._with_uom_field(odoo, "mrp.bom.line", lv)) for lv in lines]
        if operations:
            # BoM > Operations tab (mrp.routing.workcenter)
            bom_vals["operation_ids"] = [(0, 0, dict(op)) for op in operations]
        if odoo.has_field("mrp.bom", "origin"):
            bom_vals["origin"] = BOM_REFERENCES[0]
        if odoo.has_field("mrp.bom", "code"):
            bom_vals["code"] = BOM_REFERENCES[0]
        bom_id = odoo.create("mrp.bom", bom_vals)
        return bom_id[0] if isinstance(bom_id, list) else bom_id

    def _uom_category(self, odoo: OdooClient, uom_id: int) -> Optional[int]:
        cache = self.__dict__.setdefault("_uom_cat_cache", {})
        if uom_id not in cache:
            rows = odoo.read("uom.uom", uom_id, ["category_id"]) if odoo.has_field("uom.uom", "category_id") else []
            cat = rows[0].get("category_id") if rows else None
            cache[uom_id] = cat[0] if isinstance(cat, (list, tuple)) else cat
        return cache[uom_id]

    def _find_uom(self, odoo: OdooClient, text: str) -> Optional[Tuple[int, str]]:
        cache = self.__dict__.setdefault("_uom_cache", {})
        key = text.strip().lower()
        if key not in cache:
            rows = odoo.search_read("uom.uom", [("name", "=ilike", text.strip())], ["id", "name"], limit=1)
            cache[key] = (rows[0]["id"], rows[0]["name"]) if rows else None
        return cache[key]

    def _find_material(self, odoo: OdooClient, name: str) -> Optional[dict]:
        """Raw-material product by name, then Internal Reference, then the code
        after the last " - " of the name (material-name convention). Never creates."""
        cache = self.__dict__.setdefault("_material_cache", {})
        key = name.strip().lower()
        if key in cache:
            return cache[key]
        found = None
        domains = [[("name", "=ilike", name.strip())], [("default_code", "=ilike", name.strip())]]
        code = material_code_suffix(name)
        if code:
            # "TREF RED 12,7 (SAE 1010) X 6000 - 1029002" -> Internal Reference 1029002
            domains.append([("default_code", "=ilike", code)])
        for domain in domains:
            rows = odoo.search_read("product.product", domain, ["id", "uom_id", "display_name"], limit=2)
            if rows:
                if len(rows) > 1:
                    self._warn_once(f"Warning: more than one product matches raw material '{name}' - the "
                                    "first one was used. Make the name unique in Odoo to be sure.")
                uom = rows[0].get("uom_id")
                found = {"id": rows[0]["id"], "uom_id": uom[0] if isinstance(uom, (list, tuple)) else uom,
                         "uom_name": uom[1] if isinstance(uom, (list, tuple)) else ""}
                break
        cache[key] = found
        return found

    def create_material(self, odoo: OdooClient, name: str, uom: Optional[Tuple[int, str]]) -> dict:
        """Create a storable, purchasable raw-material product."""
        vals = {"name": name.strip(), "purchase_ok": True, "sale_ok": False}
        vals.update(self._storable_type_vals(odoo))
        if uom:
            vals["uom_id"] = uom[0]
            if odoo.has_field("product.template", "uom_po_id"):
                vals["uom_po_id"] = uom[0]
        tmpl_id = odoo.create("product.template", vals)
        tmpl_id = tmpl_id[0] if isinstance(tmpl_id, list) else tmpl_id
        rows = odoo.search_read("product.product", [("product_tmpl_id", "=", tmpl_id)],
                                ["id", "uom_id"], limit=1)
        if not rows:
            raise RuntimeError(f"raw material '{name}' was created but has no variant")
        u = rows[0].get("uom_id")
        found = {"id": rows[0]["id"], "uom_id": u[0] if isinstance(u, (list, tuple)) else u,
                 "uom_name": u[1] if isinstance(u, (list, tuple)) else ""}
        self.__dict__.setdefault("_material_cache", {})[name.strip().lower()] = found
        log.info("created raw material %r (product.product %s)", name, found["id"])
        return found

    def _material_vals(self, odoo: OdooClient, product: dict, qty: float,
                       uom: Optional[Tuple[int, str]], code: str, name: str) -> Optional[dict]:
        """BoM line values; None (with a warning) if the unit doesn't fit."""
        line_uom = uom[0] if uom else product["uom_id"]
        if uom and product.get("uom_id") and uom[0] != product["uom_id"]:
            if self._uom_category(odoo, uom[0]) != self._uom_category(odoo, product["uom_id"]):
                self._push_warnings.append(
                    f"Warning: [{code}] unit '{uom[1]}' doesn't fit raw material '{name}' (its unit is "
                    f"'{product.get('uom_name') or '?'}', a different kind of unit) - line skipped. Change the "
                    "unit in Inventor or the material's unit in Odoo.")
                return None
        return {"product_id": product["id"], "product_qty": qty, "product_uom_id": line_uom}

    # ------------------------------------------------------------------
    # BoM operations (BoM Operation N › Work center / Name / Duration)
    # ------------------------------------------------------------------
    def _find_workcenter(self, odoo: OdooClient, text: str) -> Optional[Tuple[int, str]]:
        """Work center by name, then by code (case-insensitive). Never creates."""
        cache = self.__dict__.setdefault("_workcenter_cache", {})
        key = text.strip().lower()
        if key not in cache:
            found = None
            for fname in ("name", "code"):
                if fname == "code" and not odoo.has_field("mrp.workcenter", "code"):
                    continue
                rows = odoo.search_read("mrp.workcenter", [(fname, "=ilike", text.strip())],
                                        ["id", "name"], limit=1)
                if rows:
                    found = (rows[0]["id"], rows[0]["name"])
                    break
            cache[key] = found
        return cache[key]

    def _check_work_orders_enabled(self, odoo: OdooClient) -> None:
        """Operations only show in Odoo when Manufacturing > Settings >
        Work Orders is on. Best effort: warn once per push if it's off."""
        if self.__dict__.get("_work_orders_checked"):
            return
        self._work_orders_checked = True
        try:
            enabled = odoo.execute("res.users", "has_group", [odoo.uid], "mrp.group_mrp_routings")
        except Exception as exc:
            log.info("could not check the Work Orders setting: %s", exc)
            return
        if enabled is False:
            self._warn_once("Warning: operations were added, but Manufacturing > Settings > Work Orders "
                            "is off in Odoo - enable it to see and use the BoM operations.")

    def create_workcenter(self, odoo: OdooClient, name: str) -> Tuple[int, str]:
        """Create a work center with Odoo's defaults (company working hours,
        100% efficiency)."""
        wc_id = odoo.create("mrp.workcenter", {"name": name.strip()})
        wc_id = wc_id[0] if isinstance(wc_id, list) else wc_id
        found = (wc_id, name.strip())
        self.__dict__.setdefault("_workcenter_cache", {})[name.strip().lower()] = found
        log.info("created work center %r (mrp.workcenter %s)", name, wc_id)
        return found

    def _operation_lines(self, odoo: OdooClient, line: dict, code: str,
                         tmpl_id: Optional[int] = None, node_key=None) -> List[dict]:
        """mrp.routing.workcenter values for this product, one per mapped
        operation slot that has a work center value on this part."""
        mapping = getattr(self, "_push_mapping", None) or {}
        raw_props = line.get("raw_props") or {}
        slots: Dict[int, Dict[str, str]] = {}
        for prop, path in mapping.items():
            parent, sub = split_path(path)
            if not parent.startswith(OPERATION_PREFIX):
                continue
            try:
                n = int(parent[len(OPERATION_PREFIX):])
            except ValueError:
                continue
            if 1 <= n <= MAX_OPERATIONS:
                slots.setdefault(n, {})[sub] = str(raw_props.get(prop) or "").strip()
        ops: List[dict] = []
        for n in sorted(slots):
            vals = slots[n]
            wc_text = vals.get("workcenter_id", "")
            if not wc_text:
                if vals.get("time_cycle_manual") or vals.get("name"):
                    self._push_warnings.append(
                        f"Warning: [{code}] operation {n} has a name/duration but no work center - skipped.")
                continue
            wc = self._find_workcenter(odoo, wc_text)
            if not wc and getattr(self, "_missing_workcenter_mode", "warn") == "create":
                wc = self.create_workcenter(odoo, wc_text)
                self._notes.append(f"Created work center “{wc_text}” in Odoo.")
            minutes = 0.0
            raw_time = vals.get("time_cycle_manual", "")
            if raw_time:
                try:
                    minutes = max(parse_number(raw_time), 0.0)
                except ConversionError:
                    self._push_warnings.append(
                        f"Warning: [{code}] duration '{raw_time}' (operation {n}) is not a number - 0 min used.")
            elif "time_cycle_manual" in vals:
                self._push_warnings.append(
                    f"Warning: [{code}] operation {n} ({wc[1]}) has no duration - 0 min used.")
            op = {
                "name": vals.get("name") or (wc[1] if wc else wc_text),
                "time_mode": "manual",
                "time_cycle_manual": minutes,
                "sequence": RELATIONAL[f"{OPERATION_PREFIX}{n}"].get("sequence", n * 10),
            }
            if not wc:
                # Listed in the result window, which can create the work
                # center and add this operation afterwards.
                self._missing_append({"kind": "workcenter", "name": wc_text, "part": code, "slot": n,
                                      "tmpl_id": tmpl_id, "node": node_key, "op": op})
                continue
            op["workcenter_id"] = wc[0]
            ops.append(op)
        if ops:
            self._check_work_orders_enabled(odoo)
        return ops

    def _has_material_value(self, line: dict) -> bool:
        mapping = getattr(self, "_push_mapping", None) or {}
        raw_props = line.get("raw_props") or {}
        return any(str(raw_props.get(prop) or "").strip() for prop, path in mapping.items()
                   if path == "bom_material.product_id")

    def _material_line(self, odoo: OdooClient, line: dict, code: str, tmpl_id: int,
                       node_key) -> Optional[dict]:
        mapping = getattr(self, "_push_mapping", None) or {}
        raw_props = line.get("raw_props") or {}
        name = qty_raw = uom_raw = qty_prop = ""
        for prop, path in mapping.items():
            parent, sub = split_path(path)
            if parent != "bom_material":
                continue
            value = str(raw_props.get(prop) or "").strip()
            if sub == "product_id":
                name = value
            elif sub == "product_qty":
                qty_raw = value
                qty_prop = prop
            elif sub == "product_uom_id":
                uom_raw = value
        if not name:
            if qty_raw or uom_raw:
                self._push_warnings.append(f"Warning: [{code}] material quantity/unit found but no material "
                                           "name on this part - raw material skipped.")
            return None
        if not qty_raw:
            self._push_warnings.append(f"Warning: [{code}] raw material '{name}' has no quantity - "
                                       "not added to the BoM.")
            return None
        try:
            qty = parse_number(qty_raw)
        except ConversionError:
            self._push_warnings.append(f"Warning: [{code}] raw material quantity '{qty_raw}' is not a "
                                       "number - not added to the BoM.")
            return None
        if qty <= 0:
            self._push_warnings.append(f"Warning: [{code}] raw material '{name}' quantity must be above 0 "
                                       "- not added to the BoM.")
            return None
        # Unit of the BoM line: the part's own value of a property mapped to
        # "Unit of measure" wins; else the unit set on the Quantity mapping
        # row; else None = the material's own unit (Odoo default).
        uom = None
        # A unit set by a RULE is the unit for a raw material the connector has
        # to create; a material that already exists keeps its own unit (the
        # client: "the unit comes from the product"). A unit from the mapping
        # or typed on Review parts applies to the BoM line as before.
        rule_unit = UOM_PATH in (line.get("rule_fields") or {})
        if uom_raw and rule_unit:
            existing = self._find_material(odoo, name)
            if existing is not None:
                return self._material_vals(odoo, existing, qty, None, code, name)
        if uom_raw:
            uom = self._find_uom(odoo, uom_raw)
            if not uom:
                self._push_warnings.append(f"Warning: [{code}] unit '{uom_raw}' not found in Odoo - raw "
                                           f"material '{name}' not added. Use the unit's name as in Odoo "
                                           "(e.g. kg, m, Units).")
                return None
        elif bom_line_unit(mapping, getattr(self, "_units", None) or {}):
            u = bom_line_unit(mapping, self._units)
            uom = (u["id"], u.get("name") or "")
        product = self._find_material(odoo, name)
        if product is None and getattr(self, "_missing_material_mode", "warn") == "create":
            product = self.create_material(odoo, name, uom)
            self._notes.append(f"Created raw material “{name}” in Odoo"
                               + (f" (unit {uom[1]})." if uom else "."))
        if product is None:
            self._missing_append({"kind": "material", "name": name, "part": code, "tmpl_id": tmpl_id,
                                  "node": node_key, "qty": qty, "uom": uom})
            return None
        return self._material_vals(odoo, product, qty, uom, code, name)

    def create_missing_materials(self, config: AppConfig, missing: List[dict]) -> Tuple[int, int, List[str]]:
        """Result window: create the raw materials that were not found and
        add their BoM lines. Returns (materials created, lines added, errors)."""
        odoo = self.test_connection(config)
        self._push_warnings = []
        self.__dict__["_material_cache"] = {}
        created, lines, errors = 0, 0, []
        for item in missing:
            if item.get("kind") != "material" or not item.get("tmpl_id"):
                continue
            name, code = item["name"], item.get("part", "")
            try:
                product = self._find_material(odoo, name)
                if product is None:
                    product = self.create_material(odoo, name, item.get("uom"))
                    created += 1
                vals = self._material_vals(odoo, product, item["qty"], item.get("uom"), code, name)
                if vals is None:
                    errors.append(_clean_warning(self._push_warnings[-1]) if self._push_warnings
                                  else f"{name}: unit doesn't fit")
                    continue
                if item.get("bom_id"):
                    odoo.write("mrp.bom", item["bom_id"],
                               {"bom_line_ids": [(0, 0, self._with_uom_field(odoo, "mrp.bom.line", vals))]})
                else:
                    self.delete_previous_bom(odoo, item["tmpl_id"])
                    item["bom_id"] = self._create_bom(odoo, item["tmpl_id"], item.get("uom_header") or
                                                      self.get_uom_id(odoo), item.get("bom_type") or "normal",
                                                      [vals])
                lines += 1
            except Exception as exc:
                log.warning("could not add raw material %r: %s", name, exc)
                errors.append(f"{name} ([{code}]): {exc}")
        return created, lines, errors

    def create_missing_workcenters(self, config: AppConfig, missing: List[dict]) -> Tuple[int, int, List[str]]:
        """Result window: create the work centers that were not found and add
        their operations to the BoMs. Returns (work centers created,
        operations added, errors)."""
        odoo = self.test_connection(config)
        self._push_warnings = []
        self.__dict__["_workcenter_cache"] = {}
        self._work_orders_checked = False
        created, added, errors = 0, 0, []
        new_boms: Dict[int, int] = {}  # tmpl_id -> BoM created here (part had no BoM yet)
        for item in missing:
            if item.get("kind") != "workcenter" or not item.get("tmpl_id"):
                continue
            name, code = item["name"], item.get("part", "")
            try:
                wc = self._find_workcenter(odoo, name)
                if wc is None:
                    wc = self.create_workcenter(odoo, name)
                    created += 1
                op = dict(item.get("op") or {}, workcenter_id=wc[0])
                op.setdefault("name", wc[1])
                bom_id = item.get("bom_id") or new_boms.get(item["tmpl_id"])
                if bom_id:
                    odoo.write("mrp.bom", bom_id, {"operation_ids": [(0, 0, op)]})
                else:
                    self.delete_previous_bom(odoo, item["tmpl_id"])
                    bom_id = self._create_bom(odoo, item["tmpl_id"], item.get("uom_header") or
                                              self.get_uom_id(odoo), item.get("bom_type") or "normal",
                                              [], operations=[op])
                    new_boms[item["tmpl_id"]] = bom_id
                item["bom_id"] = bom_id
                added += 1
            except Exception as exc:
                log.warning("could not add operation for work center %r: %s", name, exc)
                errors.append(f"{name} ([{code}]): {exc}")
        if added:
            self._check_work_orders_enabled(odoo)
        return created, added, errors

    def _missing_append(self, item: dict) -> None:
        log.warning("not found in Odoo: %s %r (part %s)", item.get("kind"), item.get("name"), item.get("part"))
        self._missing.append(item)

    def _warn_once(self, msg: str) -> None:
        if msg not in self._push_warnings:
            self._push_warnings.append(msg)
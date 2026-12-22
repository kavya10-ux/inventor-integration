"""Read Autodesk Inventor parts and assemblies into the connector's model.

Inventor counterpart of the SolidWorks connector's cad_reader.py. It hands
the rest of the app exactly the same objects (``AssemblyDocument`` /
``ComponentNode`` from models.py), so the review screens, field mapping,
rules and the Odoo push work unchanged.

Like-for-like port of the SolidWorks reader:
* the assembly tree is walked occurrence by occurrence (one node per
  instance, qty 1 - identical children are summed later by the push),
  exactly like the SolidWorks component walk;
* suppressed occurrences are skipped (SolidWorks: suppressed);
* occurrences excluded from the BOM are skipped - Inventor marks these as
  BOM structure "Reference" or "Excluded" (SolidWorks: Exclude from BOM);
* every sub-assembly is expanded once (same ``visited`` rule as before);
* the Model State of an occurrence plays the role of the SolidWorks
  configuration (same file + other model state = other product).

Not handled specially (on purpose, see the project plan): Phantom
structures, virtual components (no file - skipped with a warning) and
BOM quantities with units.
"""
from __future__ import annotations

import datetime
import decimal
import glob
import os
import time
from typing import Callable, Dict, List, Optional, Tuple

import pythoncom
import win32com.client

from .logger import get_logger
from .models import AssemblyDocument, ComponentNode


log = get_logger()


class AssemblyReadCancelled(Exception):
    """Raised internally when the user clicks Cancel on the "Reading
    Inventor assembly..." progress dialog. Callers (tray_app.py) should
    catch this separately from a genuine read failure - it's a deliberate
    stop requested by the user, not an error to report/log as one.
    """


# Progress callback signature: (status_text, current_step, total_steps).
# ``total_steps == 0`` means "indeterminate / busy" – use it for phases
# where we do not yet know how much work there is (connecting, reading
# metadata). During the top-level children traversal ``total_steps`` is
# the number of direct children of the assembly.
ProgressCb = Callable[[str, int, int], None]

# Cancel-check callback signature: takes nothing, returns True once the
# user has requested cancellation. Polled between components at every
# level of the tree (not just the top level) so a cancel request is
# noticed quickly even while deep inside a big sub-assembly.
CancelCb = Callable[[], bool]

# Per-(path, model state) cache of already-read iProperties, so the same
# part appearing many times in an assembly (bolts, washers, fasteners -
# very common) only pays for the expensive COM property round trips once.
# Keyed the same way as odoo_sync_service's NodeKey.
PropCache = Dict[Tuple[str, str], Tuple[Dict[str, str], bool]]


# Which iProperty fills which ComponentNode field. These are Inventor's
# internal (English) property names - the same on every language version.
# Every other iProperty is still read into ``raw_props`` and can be mapped
# on the Field mapping page.
INV_CONFIG = {
    "prop_part_number": "Part Number",        # Design Tracking Properties
    "prop_description": "Description",        # Design Tracking Properties
    "prop_revision": "Revision Number",       # Inventor Summary Information
    "prop_material": "Material",              # Design Tracking Properties
    "prop_cost": "Cost",                      # Design Tracking Properties
    "prop_uom": "UnitOfMeasure",              # custom (User Defined) property, as in SolidWorks
    "prop_vendor": "Vendor",                  # Design Tracking Properties
    "prop_status": "User Status",             # Design Tracking Properties
    "prop_project": "Project",                # Design Tracking Properties
    "prop_date_completed": "Engr Approved Date",  # Design Tracking Properties
    # When Part Number / Description are empty, use the file name instead.
    "fallback_to_filename": True,
    # Skip suppressed occurrences.
    "skip_suppressed": True,
    # Skip occurrences that are not part of the BOM (Reference / Excluded).
    "skip_excluded_from_bom": True,
}

# The standard iProperty sets (by internal name) whose NON-EMPTY values
# are read, plus the custom set whose values are all read (empty or not -
# a custom property exists because somebody created it, like SolidWorks
# custom properties).
_STANDARD_SETS = (
    "Inventor Summary Information",
    "Inventor Document Summary Information",
    "Design Tracking Properties",
)
_CUSTOM_SET = "Inventor User Defined Properties"
# Properties that are not text (pictures) or are pure noise for a BOM.
_SKIP_PROPERTIES = {"Thumbnail", "Part Icon"}

# DocumentTypeEnum
INV_DOC_PART = 12290
INV_DOC_ASSEMBLY = 12291
INV_DOC_DRAWING = 12292
INV_DOC_PRESENTATION = 12293

# BOMStructureEnum (resolved from Inventor's own type library when the
# early-bound wrapper is available; these are the documented values).
_BOM_STRUCTURE_FALLBACK = {
    "kDefaultBOMStructure": 51969,
    "kNormalBOMStructure": 51970,
    "kPhantomBOMStructure": 51971,
    "kReferenceBOMStructure": 51972,
    "kPurchasedBOMStructure": 51973,
    "kInseparableBOMStructure": 51974,
    "kVariesBOMStructure": 51975,
}

# ObjectTypeEnum value of VirtualComponentDefinition (documented value,
# used only when the type library constant isn't available).
_OTHER_CONST_FALLBACK = {"kVirtualComponentDefinitionObject": 100721920}

_INVENTOR_PROGID = "Inventor.Application"


def _const(name: str) -> int:
    """Inventor enum value by name. The connector uses late binding (no
    generated type library), so this is normally the documented number
    from Inventor's API reference."""
    try:
        return int(getattr(win32com.client.constants, name))
    except Exception:
        return _BOM_STRUCTURE_FALLBACK.get(name, _OTHER_CONST_FALLBACK.get(name, -1))


def get_running_inventor():
    """The running Inventor's Application object, or None when Inventor
    isn't running.

    Always a plain late-bound (dynamic) object, never pywin32's generated
    early-bound wrapper (gen_py), because:
      * Inventor returns base types (e.g. ``Document`` from ActiveDocument)
        and only late binding reaches the members of the real object
        (``AssemblyDocument.ComponentDefinition``) without casting;
      * a broken / half-built gen_py cache can't make a running Inventor
        look absent.
    Objects reached from it (documents, occurrences, ...) stay late-bound.
    """
    import pywintypes

    try:
        unknown = pythoncom.GetActiveObject(pywintypes.IID(_INVENTOR_PROGID))
    except pythoncom.com_error:
        return None
    return win32com.client.dynamic.Dispatch(unknown.QueryInterface(pythoncom.IID_IDispatch))


class InventorConnector:
    def connect(self):
        pythoncom.CoInitialize()
        app = get_running_inventor()
        if app is None:
            raise RuntimeError("Inventor is not running.")
        return app

    # ── starting Inventor when it isn't running ───────────────────────────
    STARTUP_TIMEOUT_S = 300

    @staticmethod
    def _inventor_exe() -> Optional[str]:
        """Path of Inventor.exe from the COM registration (works for any
        install folder / version), else the newest standard install."""
        try:
            import winreg

            clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"{_INVENTOR_PROGID}\CLSID")
            server = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32")
        except Exception:
            server = ""
        server = (server or "").strip()
        if server.startswith('"'):
            exe = server[1:].split('"', 1)[0]
        else:
            exe = server.split(" /", 1)[0].strip()
        if exe and os.path.isfile(exe):
            return exe
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"):
            guesses = sorted(glob.glob(os.path.join(base, "Autodesk", "Inventor 20*", "Bin", "Inventor.exe")))
            if guesses:
                return guesses[-1]
        return None

    def connect_or_start(self, progress_cb: Optional["ProgressCb"] = None,
                         cancel_check: Optional["CancelCb"] = None):
        """Connect to Inventor; if it isn't running, start it (visible,
        exactly as if the user had opened it) and wait until it's ready.
        The UI stays responsive and Cancel works while waiting."""
        try:
            return self.connect()
        except RuntimeError:
            pass
        import subprocess

        exe = self._inventor_exe()
        log.info("Inventor is not running - starting it (%s)", exe or "via COM")
        t0 = time.monotonic()

        def status(text):
            if progress_cb is not None:
                progress_cb(text, 0, 0)

        def wait(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                if cancel_check is not None and cancel_check():
                    raise AssemblyReadCancelled("Cancelled while Inventor was starting.")
                time.sleep(0.05)

        status("Starting Inventor… this can take a minute")
        if exe:
            subprocess.Popen([exe], close_fds=True)
        else:
            # No exe found: let COM start it (blocks until it registers).
            pythoncom.CoInitialize()
            app = win32com.client.dynamic.Dispatch(_INVENTOR_PROGID)
            try:
                app.Visible = True
            except Exception:
                pass

        # 1) Wait until Inventor registers itself for automation.
        app = None
        while app is None:
            elapsed = time.monotonic() - t0
            if elapsed > self.STARTUP_TIMEOUT_S:
                raise RuntimeError("Inventor didn't start within 5 minutes. Start it manually and try again.")
            status(f"Starting Inventor… {int(elapsed)}s")
            pythoncom.CoInitialize()
            app = get_running_inventor()
            if app is None:
                wait(0.5)

        # 2) Wait until its start-up (add-ins, licence, UI) has finished:
        #    Inventor reports this through Application.Ready.
        while True:
            elapsed = time.monotonic() - t0
            try:
                done = bool(app.Ready)
            except Exception:
                done = None
            if done or elapsed > self.STARTUP_TIMEOUT_S:
                break
            if done is None:
                wait(3.0)               # property not available: give it a moment
                break
            status(f"Starting Inventor… {int(elapsed)}s")
            wait(0.5)
        try:
            app.Visible = True
        except Exception:
            pass
        log.info("Inventor started and ready in %.1fs", time.monotonic() - t0)
        return self.connect()

    def get_active_document(self):
        app = self.connect()
        try:
            doc = app.ActiveDocument
        except Exception:
            doc = None
        if doc is None:
            raise RuntimeError("No active Inventor document was found.")
        return doc

    def is_running(self) -> bool:
        try:
            self.connect()
            return True
        except Exception:
            return False


class InventorBomReader:
    def __init__(self):
        self._last_doc = None

        # Diagnostic timing, reset at the start of every read_assembly()
        # call (see the summary log line at the end of that method), so we
        # can see WHERE time goes on a big file - property collection vs.
        # everything else per component.
        self._timing_properties_sec = 0.0
        self._timing_properties_calls = 0
        self._timing_structural_sec = 0.0
        self._timing_component_count = 0
        self._timing_read_start = time.perf_counter()

    def read_assembly(
        self,
        doc,
        source_mode: str,
        progress_cb: Optional[ProgressCb] = None,
        cancel_check: Optional[CancelCb] = None,
    ) -> AssemblyDocument:
        read_start = time.perf_counter()
        self._timing_properties_sec = 0.0
        self._timing_properties_calls = 0
        self._timing_structural_sec = 0.0
        self._timing_component_count = 0
        self._timing_read_start = read_start

        if progress_cb is not None:
            progress_cb("Reading assembly metadata...", 0, 0)

        doc_type = _document_type(doc)
        if doc_type == INV_DOC_PART:
            return self.read_part(doc, source_mode, progress_cb)
        if doc_type == INV_DOC_DRAWING:
            raise RuntimeError("The active Inventor document is a drawing - open a part (.ipt) or an assembly (.iam).")
        if doc_type == INV_DOC_PRESENTATION:
            raise RuntimeError("The active Inventor document is a presentation (.ipn) - open a part (.ipt) or an assembly (.iam).")
        if doc_type != INV_DOC_ASSEMBLY:
            raise RuntimeError("The active Inventor document is not a part or an assembly - open a .ipt or .iam file.")

        asm_path = _full_file_name(doc)
        conf_name = _active_model_state(doc)

        asm_prop_start = time.perf_counter()
        asm_props = self.collect_properties(doc)
        self._timing_properties_sec += time.perf_counter() - asm_prop_start
        self._timing_properties_calls += 1

        asm_filename = os.path.basename(asm_path) if asm_path else "Untitled.iam"
        asm_name = os.path.splitext(asm_filename)[0]
        try:
            occurrences = doc.ComponentDefinition.Occurrences
        except Exception as exc:
            raise RuntimeError("Could not read the assembly's components.") from exc

        warnings: List[str] = []
        if not asm_path:
            warnings.append("Assembly is not saved yet - save it before pushing")

        if progress_cb is not None:
            progress_cb(f"Reading {asm_filename} components...", 0, 0)

        children = self.build_tree(
            occurrences, level=0, progress_cb=progress_cb, cancel_check=cancel_check
        )

        total_elapsed = time.perf_counter() - read_start
        accounted = self._timing_properties_sec + self._timing_structural_sec
        log.info(
            "Assembly read timing: total=%.2fs | property collection=%.2fs "
            "across %d distinct part/model-state combos actually queried "
            "(cache hits for repeats are not counted here) | structural "
            "occurrence reads=%.2fs across %d occurrences | unaccounted "
            "(tree-walk overhead, progress callbacks)=%.2fs",
            total_elapsed,
            self._timing_properties_sec, self._timing_properties_calls,
            self._timing_structural_sec, self._timing_component_count,
            max(total_elapsed - accounted, 0.0),
        )

        return AssemblyDocument(
            source_mode=source_mode,
            filename=asm_filename,
            full_path=asm_path,
            configuration=conf_name,
            part_number=asm_props.get(INV_CONFIG["prop_part_number"], "").strip() or asm_name,
            description=asm_props.get(INV_CONFIG["prop_description"], "").strip() or asm_name,
            properties=asm_props,
            children=children,
            warnings=warnings,
        )

    def read_part(self, doc, source_mode: str, progress_cb: Optional[ProgressCb] = None) -> AssemblyDocument:
        """A single .ipt as the top-level document: same shape as an
        assembly (so the review/push screens work unchanged) but with no
        children and ``is_part=True``."""
        if progress_cb is not None:
            progress_cb("Reading part properties...", 0, 0)
        path = _full_file_name(doc)
        conf_name = _active_model_state(doc)
        props = self.collect_properties(doc)
        filename = os.path.basename(path) if path else "Untitled.ipt"
        base = os.path.splitext(filename)[0]
        part_number = props.get(INV_CONFIG["prop_part_number"], "").strip()
        description = props.get(INV_CONFIG["prop_description"], "").strip()
        warnings = []
        if not path:
            warnings.append("Part is not saved yet - save it before pushing")
        if not props:
            warnings.append("No iProperties found")
        log.info("Part read: %s (%d properties)", filename, len(props))
        return AssemblyDocument(
            source_mode=source_mode,
            filename=filename,
            full_path=path,
            configuration=conf_name,
            part_number=part_number or base,
            description=description or base,
            properties=props,
            children=[],
            is_part=True,
            warnings=warnings,
        )

    def build_tree(
        self,
        occurrences,
        level: int = 0,
        visited: Optional[set] = None,
        progress_cb: Optional[ProgressCb] = None,
        cancel_check: Optional[CancelCb] = None,
        prop_cache: Optional[PropCache] = None,
    ) -> List[ComponentNode]:
        """One ComponentNode per occurrence (instance) in ``occurrences``
        - a ComponentOccurrences collection or an occurrence's
        SubOccurrences - recursing into sub-assemblies."""
        if visited is None:
            visited = set()
        if prop_cache is None:
            prop_cache = {}

        nodes: List[ComponentNode] = []
        items = _collection_items(occurrences)
        if not items:
            return nodes

        is_top = level == 0 and progress_cb is not None
        total = len(items) if is_top else 0

        if is_top and total > 0:
            progress_cb(f"Found {total} top-level components", 0, total)

        for idx, occ in enumerate(items, start=1):
            if cancel_check is not None and cancel_check():
                raise AssemblyReadCancelled("Assembly read cancelled by user.")

            if is_top:
                progress_cb(f"Reading component {idx}/{total}...", idx - 1, total)

            if INV_CONFIG["skip_suppressed"] and self._is_suppressed(occ):
                if is_top:
                    progress_cb(f"Skipped component {idx}/{total} (suppressed)", idx, total)
                continue
            if INV_CONFIG["skip_excluded_from_bom"] and self._is_excluded_from_bom(occ):
                if is_top:
                    progress_cb(f"Skipped component {idx}/{total} (excluded from BOM)", idx, total)
                continue
            if self._is_virtual(occ):
                # A virtual component has no file, so it has no path to be
                # matched on. Not supported in this version: skipped and
                # logged (it would otherwise collide with every other
                # file-less item).
                log.warning("Virtual component %r at level %d skipped (no file)",
                            _safe_name(occ), level)
                if is_top:
                    progress_cb(f"Skipped component {idx}/{total} (virtual, no file)", idx, total)
                continue

            try:
                node = self.read_component(occ, level, prop_cache=prop_cache)
                nodes.append(node)

                if is_top:
                    progress_cb(f"Component {idx}/{total}: {node.filename}", idx, total)

                visit_key = (node.path.lower(), node.configuration.lower())
                if node.is_assembly and visit_key not in visited:
                    visited.add(visit_key)
                    try:
                        sub = occ.SubOccurrences
                    except Exception:
                        sub = None
                    if sub is not None:
                        node.children = self.build_tree(
                            sub, level + 1, visited, progress_cb, cancel_check, prop_cache,
                        )
                        for child in node.children:
                            child.parent_id = node.node_id
            except AssemblyReadCancelled:
                raise
            except Exception as exc:
                log.warning(
                    "Component %d/%d at level %d could not be read (missing or "
                    "unresolved file?): %s",
                    idx, max(total, idx), level, exc,
                )
                if is_top:
                    progress_cb(f"Component {idx}/{total}: unreadable, skipped ({exc})", idx, total)
                nodes.append(self._make_unreadable_node(level, exc))
                continue

        return nodes

    def _make_unreadable_node(self, level: int, exc: Exception) -> ComponentNode:
        """Placeholder used when an occurrence could not be read at all
        (instead of raising and aborting the whole BOM read).

        Surfaces as a single "NEEDS REVIEW" line in the review dialog so the
        user can go fix/resolve the component in Inventor and re-run,
        rather than losing the entire push.
        """
        return ComponentNode(
            node_id=f"unreadable|{id(exc)}|{level}",
            filename="UNREADABLE COMPONENT",
            path="",
            configuration="",
            part_number="NEEDS REVIEW",
            description=f"Could not read this component from Inventor: {exc}",
            revision="",
            material="",
            cost="",
            uom="",
            vendor="",
            status="",
            project="",
            date_completed="",
            file_ext="",
            level=level,
            warnings=[f"Unreadable component: {exc}"],
            is_assembly=False,
        )

    def read_component(
        self, occ, level: int, prop_cache: Optional[PropCache] = None
    ) -> ComponentNode:
        call_start = time.perf_counter()
        prop_time_this_call = 0.0

        try:
            doc = occ.Definition.Document
        except Exception:
            doc = None
        self._last_doc = doc
        path = ""
        props: Dict[str, str] = {}
        is_assembly = False

        configuration = _occurrence_model_state(occ)

        if doc is not None:
            path = _full_file_name(doc)

            cache_key = (path.lower(), configuration.lower()) if path else None
            cached = prop_cache.get(cache_key) if (prop_cache is not None and cache_key) else None
            if cached is not None:
                props, is_assembly = cached
            else:
                prop_start = time.perf_counter()
                try:
                    props = self.collect_properties(doc)
                    is_assembly = _document_type(doc) == INV_DOC_ASSEMBLY
                except Exception:
                    pass
                prop_time_this_call = time.perf_counter() - prop_start
                self._timing_properties_sec += prop_time_this_call
                self._timing_properties_calls += 1
                if prop_cache is not None and cache_key:
                    prop_cache[cache_key] = (props, is_assembly)
        else:
            # The referenced file couldn't be loaded (moved, renamed, or
            # not found through the active Inventor project): keep its
            # path if Inventor still knows it, without properties.
            try:
                path = str(occ.ReferencedDocumentDescriptor.FullDocumentName or "")
            except Exception:
                path = ""

        filename = os.path.basename(path) if path else "UNKNOWN"
        base = os.path.splitext(filename)[0]
        ext = os.path.splitext(filename)[1].lower()

        part_number = props.get(INV_CONFIG["prop_part_number"], "").strip()
        description = props.get(INV_CONFIG["prop_description"], "").strip()
        if INV_CONFIG["fallback_to_filename"]:
            if not part_number:
                part_number = base
            if not description:
                description = base

        warnings = []
        if ext not in (".iam", ".ipt"):
            warnings.append(f"Non-native file ({ext or 'unknown'})")
        if not props:
            warnings.append("No iProperties found")

        self._timing_component_count += 1
        self._timing_structural_sec += (time.perf_counter() - call_start) - prop_time_this_call

        if self._timing_component_count % 100 == 0:
            elapsed = time.perf_counter() - self._timing_read_start
            log.info(
                "Assembly read checkpoint: %d components processed, "
                "%.1fs elapsed | property collection=%.1fs across %d "
                "distinct part/model-state combos | structural reads=%.1fs",
                self._timing_component_count, elapsed,
                self._timing_properties_sec, self._timing_properties_calls,
                self._timing_structural_sec,
            )

        node_id = f"{path.lower()}|{configuration.lower()}|{level}"
        return ComponentNode(
            node_id=node_id,
            filename=filename,
            path=path,
            configuration=configuration,
            part_number=part_number,
            description=description,
            revision=props.get(INV_CONFIG["prop_revision"], "").strip(),
            material=props.get(INV_CONFIG["prop_material"], "").strip(),
            cost=props.get(INV_CONFIG["prop_cost"], "").strip(),
            uom=props.get(INV_CONFIG["prop_uom"], "").strip(),
            vendor=props.get(INV_CONFIG["prop_vendor"], "").strip(),
            status=props.get(INV_CONFIG["prop_status"], "").strip(),
            project=props.get(INV_CONFIG["prop_project"], "").strip(),
            date_completed=props.get(INV_CONFIG["prop_date_completed"], "").strip(),
            file_ext=ext,
            level=level,
            warnings=warnings,
            raw_props=props,
            is_assembly=is_assembly,
        )

    def collect_properties(self, doc) -> Dict[str, str]:
        """All iProperties of ``doc`` as {name: text}.

        Standard sets (Summary, Document Summary, Design Tracking): only
        properties that have a value. Custom set (User Defined): every
        property. If a custom property has the same name as a standard
        one, the standard value is kept. Never raises."""
        props: Dict[str, str] = {}
        try:
            sets = doc.PropertySets
        except Exception as exc:
            log.warning("Could not read iProperties: %s", exc)
            return props
        for set_name in _STANDARD_SETS:
            for name, text in _read_property_set(sets, set_name):
                if text:
                    props.setdefault(name, text)
        for name, text in _read_property_set(sets, _CUSTOM_SET):
            props.setdefault(name, text)
        return props

    def _is_suppressed(self, occ) -> bool:
        try:
            return bool(occ.Suppressed)
        except Exception:
            return False

    def _is_excluded_from_bom(self, occ) -> bool:
        """Inventor's counterpart of SolidWorks "Exclude from BOM": the
        occurrence is Excluded, or its BOM structure is Reference (on the
        occurrence, or - when the occurrence uses the default - on the
        part/assembly itself)."""
        try:
            if bool(occ.Excluded):
                return True
        except Exception:
            pass
        reference = _const("kReferenceBOMStructure")
        default = _const("kDefaultBOMStructure")
        try:
            structure = int(occ.BOMStructure)
        except Exception:
            return False
        if structure == default:
            try:
                structure = int(occ.Definition.BOMStructure)
            except Exception:
                return False
        return structure == reference

    def _is_virtual(self, occ) -> bool:
        """A virtual component (BOM item without a file). Inventor returns
        no ReferencedDocumentDescriptor for those."""
        try:
            if int(occ.Definition.Type) == _const("kVirtualComponentDefinitionObject"):
                return True
        except Exception:
            pass
        try:
            return occ.ReferencedDocumentDescriptor is None
        except Exception:
            return False


# ── small COM helpers ───────────────────────────────────────────────────

def _com(obj, name, *args):
    """Read a COM member that late binding may expose either as a property
    or as a method: a member that already returned a COM object is used as
    is (CDispatch objects are callable - calling them would invoke their
    default member instead)."""
    attr = getattr(obj, name)
    if hasattr(attr, "_oleobj_"):
        return attr
    return attr(*args) if callable(attr) else attr


def _call(obj, name, *args):
    attr = getattr(obj, name)
    return attr(*args) if callable(attr) else attr


def _collection_items(collection) -> list:
    """Items of an Inventor collection (1-based Item(i)) as a list."""
    if collection is None:
        return []
    try:
        count = int(collection.Count)
    except Exception:
        return []
    items = []
    for i in range(1, count + 1):
        try:
            items.append(collection.Item(i))
        except Exception as exc:
            log.warning("Could not read collection item %d/%d: %s", i, count, exc)
    return items


def _document_type(doc) -> Optional[int]:
    try:
        return int(doc.DocumentType)
    except Exception:
        return None


def _full_file_name(doc) -> str:
    try:
        return str(doc.FullFileName or "")
    except Exception:
        return ""


def _safe_name(occ) -> str:
    try:
        return str(occ.Name or "")
    except Exception:
        return "?"


def _active_model_state(doc) -> str:
    """Name of the document's active Model State ("" before Inventor 2022
    or when it can't be read)."""
    try:
        return str(doc.ComponentDefinition.ModelStates.ActiveModelState.Name or "")
    except Exception:
        return ""


def _occurrence_model_state(occ) -> str:
    """Model State this occurrence uses (the SolidWorks "referenced
    configuration" counterpart). "" when not available."""
    try:
        return str(occ.ActiveModelState or "")
    except Exception:
        return ""


def _read_property_set(sets, set_name: str):
    """Yield (name, text) for every property of one iProperty set."""
    try:
        prop_set = sets.Item(set_name)
    except Exception:
        return
    for prop in _collection_items(prop_set):
        try:
            name = str(prop.Name or "").strip()
        except Exception:
            continue
        if not name or name in _SKIP_PROPERTIES:
            continue
        try:
            value = prop.Value
        except Exception:
            continue
        yield name, _property_text(value)


def _property_text(value) -> str:
    """iProperty value as display text: dates as YYYY-MM-DD (Inventor's
    "no date" 1601-01-01 as ""), numbers without trailing zeros, Yes/No
    for booleans."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (datetime.datetime, datetime.date)):
        if value.year <= 1601:
            return ""
        return value.strftime("%Y-%m-%d")
    if isinstance(value, decimal.Decimal):
        text = format(value.normalize(), "f")
        return text
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if hasattr(value, "_oleobj_"):
        return ""          # a COM object (picture etc.), not text
    return str(value).strip()


# ── opening a file ──────────────────────────────────────────────────────

def open_assembly_document(app, path: str, doc_type: Optional[int] = None):
    """Open ``path`` in Inventor (visible) and return the Document.

      1. already open in Inventor -> reuse it (and activate it);
      2. otherwise Documents.Open(path, True).

    ``doc_type`` is accepted for call compatibility and not needed:
    Inventor detects the type from the file.
    """
    full = os.path.normpath(path)
    target = os.path.normcase(os.path.abspath(full))

    # 1. Already open?
    try:
        for doc in _collection_items(app.Documents):
            if os.path.normcase(os.path.abspath(_full_file_name(doc) or "?")) == target:
                try:
                    doc.Activate()
                except Exception:
                    pass
                log.info("document already open in Inventor: %s", full)
                return doc
    except Exception:
        pass

    # 2. Open it.
    try:
        doc = app.Documents.Open(full, True)
    except Exception as exc:
        detail = _describe_open_error(exc)
        log.warning("could not open %s: %s", full, exc)
        raise RuntimeError(f"Inventor could not open {os.path.basename(full)}" + (f" ({detail})" if detail else "")) from exc
    if doc is None:
        raise RuntimeError(f"Inventor could not open {os.path.basename(full)}")
    return doc


def _describe_open_error(exc: Exception) -> str:
    """Short readable reason from a COM error raised by Documents.Open."""
    text = ""
    try:
        excepinfo = exc.args[2] if len(exc.args) > 2 else None
        if excepinfo and len(excepinfo) > 2 and excepinfo[2]:
            text = str(excepinfo[2])
    except Exception:
        text = ""
    text = text or str(exc)
    low = text.lower()
    if "newer" in low or "later version" in low:
        return "file was saved in a newer Inventor version"
    if "not found" in low or "cannot find" in low:
        return "file not found"
    if "access" in low or "locked" in low or "in use" in low:
        return "file is open in another program / locked"
    return text.strip()[:200]


class CadSourceResolver:
    def __init__(self, connector: InventorConnector, reader: InventorBomReader):
        self.connector = connector
        self.reader = reader

    def read_active_assembly(
        self,
        progress_cb: Optional[ProgressCb] = None,
        cancel_check: Optional[CancelCb] = None,
    ) -> AssemblyDocument:
        if progress_cb is not None:
            progress_cb("Connecting to Inventor...", 0, 0)
        doc = self.connector.get_active_document()
        return self.reader.read_assembly(
            doc, source_mode="active", progress_cb=progress_cb, cancel_check=cancel_check
        )

    def read_mapped_assembly(
        self,
        path: str,
        progress_cb: Optional[ProgressCb] = None,
        cancel_check: Optional[CancelCb] = None,
    ) -> AssemblyDocument:
        if progress_cb is not None:
            progress_cb("Connecting to Inventor...", 0, 0)
        if not path:
            raise RuntimeError("Select a part or assembly file first.")
        if not os.path.isfile(path):
            raise RuntimeError(f"File not found: {path}")
        # Opening a file doesn't need Inventor to be open already: start
        # it if necessary, then open the file in it.
        app = self.connector.connect_or_start(progress_cb, cancel_check)
        if not path:
            raise RuntimeError("Select a part or assembly file first.")
        if not os.path.isfile(path):
            raise RuntimeError(f"File not found: {path}")
        if progress_cb is not None:
            progress_cb(f"Opening {os.path.basename(path)}...", 0, 0)
        doc = open_assembly_document(app, path)
        return self.reader.read_assembly(
            doc, source_mode="mapped", progress_cb=progress_cb, cancel_check=cancel_check
        )

    def resolve(
        self,
        source_mode: str,
        path: str = "",
        progress_cb: Optional[ProgressCb] = None,
        cancel_check: Optional[CancelCb] = None,
    ) -> AssemblyDocument:
        if source_mode == "mapped":
            return self.read_mapped_assembly(path, progress_cb, cancel_check)
        return self.read_active_assembly(progress_cb, cancel_check)


def flatten_nodes(nodes: List[ComponentNode]) -> List[ComponentNode]:
    flat: List[ComponentNode] = []
    for node in nodes:
        flat.append(node)
        flat.extend(flatten_nodes(node.children))
    return flat

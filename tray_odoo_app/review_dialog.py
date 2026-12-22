from __future__ import annotations

import os
import re
from urllib.parse import urlparse

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
)

from .cad_reader import CadSourceResolver, flatten_nodes
from .logger import LOG_PATH, get_logger
from .mapping_page import MappingPage
from .models import AppConfig, AssemblyDocument
from .odoo_sync_service import OdooSyncService
from .parts_page import PartsPage
from .review_editor import OdooLookups
from .progress_dialog import ProgressDialog
from .result_dialog import PushResultDialog
from .review_model import OdooStatus, build_rows, collect_prop_stats, lookup_odoo_status, unique_rows
from .rules_page import RulesPage
from .selection_service import BomSelectionService
from .summary_page import SummaryPage
from .theme import C
from .thumbnails import ThumbnailLoader
from .image_exporter import set_main_thread_invoker
from .push_worker import MainThreadInvoker, start_push_thread
from .history_service import entry_from_result
from .ui_widgets import (
    ConnectionStatusBar,
    SidebarInfo,
    StepSidebar,
    button,
    label,
    make_icon,
)


log = get_logger()

PAGE_PARTS, PAGE_MAPPING, PAGE_SUMMARY, PAGE_RULES = range(4)
STEP_CONNECT, STEP_SCAN, STEP_MAP, STEP_RULES, STEP_REVIEW, STEP_PUSH = range(6)
PAGE_FOR_STEP = {STEP_MAP: PAGE_MAPPING, STEP_RULES: PAGE_RULES, STEP_REVIEW: PAGE_PARTS,
                 STEP_PUSH: PAGE_SUMMARY}
STEP_FOR_PAGE = {v: k for k, v in PAGE_FOR_STEP.items()}


# "Product 3/20: [pn] desc" / "Product 3/20 done: [pn]" / "Product 3/20 FAILED: [pn] - skipped"
# "BOM 1/4: [pn] (5 lines)" / "BOM 1/4 done: [pn]" / "BOM 1/4 skipped: [pn]"
_PUSH_LINE = re.compile(r"^(Product|BOM) \d+/\d+(?: (done|FAILED|skipped))?: \[(.*?)\]")


def _push_phase(text: str) -> int:
    t = (text or "").lower()
    if t.startswith("product"):
        return 1
    if t.startswith("bom"):
        return 2
    if "complete" in t:
        return 3
    return 0


class PushDock(QFrame):
    """Compact progress strip shown at the bottom of the review window
    while the push window is minimized. Click it to open the push window."""

    def __init__(self, on_open, on_cancel, parent=None):
        super().__init__(parent)
        self.setObjectName("PushDock")
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(
            f"QFrame#PushDock {{ background: {C.CARD}; border: 1px solid {C.LINE};"
            f" border-left: 4px solid {C.BRAND}; border-radius: 10px; }}"
            f"QFrame#PushDock:hover {{ background: #F7F8FC; }}"
        )
        self._on_open = on_open
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(12)
        icon = label()
        icon.setPixmap(make_icon("upload", C.BRAND, 20).pixmap(20, 20))
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label("")
        self.title.setStyleSheet("font-weight: 700;")
        self.status = label("", "small")
        col.addWidget(self.title)
        col.addWidget(self.status)
        lay.addLayout(col, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(220)
        lay.addWidget(self.bar)
        self.pct = label("")
        self.pct.setStyleSheet(f"font-weight: 700; color: {C.INK_2};")
        self.pct.setFixedWidth(40)
        lay.addWidget(self.pct)
        lay.addWidget(button("Open", variant="primary", size="sm", on_click=on_open))
        self.cancel = button("Cancel", variant="ghost", size="sm", on_click=on_cancel)
        lay.addWidget(self.cancel)
        for w in (icon, self.title, self.status, self.bar, self.pct):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setToolTip("The push is running in the background - click to open the push window")

    def update_state(self, title: str, status: str, percent):
        self.title.setText(title)
        fm = self.status.fontMetrics()
        self.status.setText(fm.elidedText(status or "", Qt.ElideRight, max(200, self.status.width())))
        if percent is None:
            self.bar.setRange(0, 0)
            self.pct.setText("")
        else:
            self.bar.setRange(0, 100)
            self.bar.setValue(percent)
            self.pct.setText(f"{percent}%")

    def set_cancelling(self):
        self.cancel.setEnabled(False)
        self.cancel.setText("Cancelling…")

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._on_open()
        super().mouseReleaseEvent(event)


class AssemblyReviewDialog(QDialog):
    """Wizard-style review of a pre-loaded Inventor assembly.

    Left: indigo step sidebar (Connect ✓, Scan ✓, Map fields, Review
    parts, Push). Right: the active page. The push itself still runs
    synchronously on the main thread (required for the Inventor COM
    calls used by the thumbnail exporter), exactly as before.
    """

    def __init__(
        self,
        config: AppConfig,
        assembly: AssemblyDocument,
        sync_service: OdooSyncService,
        selection_service: BomSelectionService,
        source_resolver: CadSourceResolver,
        icon,
        parent=None,
        prefetched=None,
    ):
        super().__init__(parent)
        self.config = config
        self.assembly = assembly
        self.sync_service = sync_service
        self.selection_service = selection_service
        self.source_resolver = source_resolver
        self.icon = icon
        # Optional: absent on an older sync_service that predates the
        # field-mapping feature - the mapping page just shows nothing saved.
        self.mapping_service = getattr(sync_service, "mapping_service", None)
        # Set by TrayApplication after construction (optional) - used for
        # "push finished" notifications while the window is minimized.
        self.tray_icon = None
        self.history = None  # PushHistory, set by TrayApplication (optional)
        self._pending_result = None
        self._pushing = False
        self._progress = None
        self._push_thread = None
        self._push_worker = None
        self._invoker = None
        self._push_name = ""

        self.setWindowTitle(f"Inventor Connector - {assembly.filename or 'Assembly review'}")
        self.setWindowIcon(icon)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(Qt.WindowMinimizeButtonHint, True)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(1400, 880)
        self.setMinimumSize(1120, 700)

        # ── Data ────────────────────────────────────────────────────────
        self.root_row = build_rows(assembly)
        flat_nodes = flatten_nodes(assembly.children)
        self._instance_count = len(flat_nodes)
        self._sub_assembly_count = sum(1 for n in flat_nodes if n.is_assembly)
        self._unique_count = len(unique_rows(self.root_row)) - 1  # minus the root

        saved_mapping = {}
        if self.mapping_service is not None:
            try:
                saved_mapping = self.mapping_service.load_mapping()
            except Exception as exc:
                log.warning("could not load saved field mapping: %s", exc)

        odoo_fields, fields_error, status = {}, None, OdooStatus(error="Not connected")
        uoms = []
        pre = prefetched or {}
        try:
            # Connection + field list were usually fetched in the
            # background while Inventor was being read (tray_app).
            odoo = pre.get("odoo") or self.sync_service.test_connection(self.config)
            if pre.get("fields") is not None:
                odoo_fields = pre["fields"]
                fields_error = pre.get("fields_error")
            else:
                try:
                    odoo_fields = odoo.list_writable_fields("product.template")
                except Exception as exc:
                    fields_error = str(exc)
            try:
                uoms = odoo.list_uoms()
            except Exception as exc:
                log.warning("could not load units of measure: %s", exc)
            codes = [r.part_number for r in unique_rows(self.root_row)]
            status = lookup_odoo_status(self.sync_service, odoo, codes)
            if not status.ok:
                log.warning("review: Odoo status lookup failed: %s", status.error)
        except Exception as exc:
            fields_error = f"Could not connect to Odoo ({exc})."
            status = OdooStatus(ok=False, error=str(exc))
            log.warning("review: could not reach Odoo: %s", exc)
        self.odoo_status = status

        # ── Layout ──────────────────────────────────────────────────────
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        host = urlparse(config.odoo_url).netloc or config.odoo_url
        self.sidebar = StepSidebar([
            ("Connect", config.db or host, False),
            ("Scan part" if assembly.is_part else "Scan assembly",
             "Single part" if assembly.is_part else f"{self._unique_count} unique parts", False),
            ("Map fields", "", True),
            ("Rules", "", True),
            ("Review parts", "", True),
            ("Push to Odoo", "Summary & confirm", True),
        ])
        self.sidebar.step_clicked.connect(self._on_step_clicked)
        self.sidebar_info = SidebarInfo(
            assembly.filename or assembly.part_number or "Assembly",
            [
                f"Configuration: {assembly.configuration or '-'}",
                ("Single part" if assembly.is_part else
                 f"{self._instance_count} instances · {self._sub_assembly_count} sub-assemblies"),
            ],
            thumb=True,
        )
        self.sidebar.footer.addWidget(self.sidebar_info)
        if assembly.is_part:
            self.sidebar_info.thumb.set_kind(False, ".ipt")
        self.sidebar_info.thumb.set_loading(bool(assembly.full_path))
        ThumbnailLoader.instance().request(
            assembly.full_path, lambda _p, pm: self.sidebar_info.thumb.set_pixmap(pm))
        # Warm previews for every part in the background, so clicking a
        # row shows its picture right away.
        ThumbnailLoader.instance().prefetch(r.path for r in unique_rows(self.root_row))
        root.addWidget(self.sidebar)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        root.addLayout(right, 1)

        self.stack = QStackedWidget()
        self.mapping_page = MappingPage(
            collect_prop_stats(self.root_row), saved_mapping, odoo_fields, fields_error,
            self.mapping_service,
            fields_loader=self._load_odoo_fields,
            parts=self._preview_parts(),
            uoms=uoms,
            uoms_loader=lambda: self.sync_service.test_connection(self.config).list_uoms(),
            title=assembly.filename or assembly.part_number or "",
        )
        # Rules tab (created before the parts page, which applies its rules).
        self.rules_page = RulesPage(
            collect_prop_stats(self.root_row), list(unique_rows(self.root_row)), self.mapping_service,
            mapping_provider=self.mapping_page.effective_mapping,
            labels_provider=self.mapping_page.field_labels,
            fields_provider=lambda: self.mapping_page.odoo_fields,
        )
        # Dropdown lists for the editable review (loaded from Odoo on first use).
        self.lookups = OdooLookups({
            "workcenters": lambda: self.sync_service.test_connection(self.config).list_workcenters(),
            "categories": lambda: self.sync_service.test_connection(self.config).list_categories(),
            "materials": lambda: self.sync_service.test_connection(self.config).list_materials(),
        }, uoms=uoms)
        self.parts_page = PartsPage(
            self.root_row, config.odoo_url,
            mapping_provider=self.mapping_page.effective_mapping,
            labels_provider=self.mapping_page.field_labels,
            options_provider=self.mapping_page.effective_options,
            fields_provider=lambda: self.mapping_page.odoo_fields,
            lookups=self.lookups,
            rules_provider=lambda: self.rules_page.effective_rules(),
        )
        self.summary_page = SummaryPage()
        self.stack.addWidget(self.parts_page)     # PAGE_PARTS
        self.stack.addWidget(self.mapping_page)   # PAGE_MAPPING
        self.stack.addWidget(self.summary_page)   # PAGE_SUMMARY
        self.stack.addWidget(self.rules_page)     # PAGE_RULES
        right.addWidget(self.stack, 1)

        # Minimized push window lands here (see PushDock).
        self._dock_holder = QFrame()
        dh = QVBoxLayout(self._dock_holder)
        dh.setContentsMargins(24, 0, 24, 10)
        self.push_dock = PushDock(self._restore_progress, self.cancel_push)
        dh.addWidget(self.push_dock)
        self._dock_holder.setVisible(False)
        right.addWidget(self._dock_holder)

        self.parts_page.set_odoo_status(status)
        self.parts_page.attach_changed.connect(self._update_footer)
        self.parts_page.edits_changed.connect(self._update_footer)
        self.parts_page.edits_changed.connect(self._update_sidebar)
        self.parts_page.refresh_requested.connect(self.refresh_odoo_status)
        self.mapping_page.dirty_changed.connect(lambda _d: self._update_sidebar())
        self.mapping_page.saved.connect(self._on_mapping_saved)
        self.rules_page.rules_changed.connect(self._on_rules_changed)
        self.summary_page.save_mapping_requested.connect(self._save_mapping_from_summary)

        # Footer (per-page actions)
        footer = QFrame()
        footer.setProperty("bar", "bottom")
        footer.setFixedHeight(64)
        f = QHBoxLayout(footer)
        f.setContentsMargins(24, 0, 24, 0)
        f.setSpacing(8)
        self.back_button = button("Back", size="lg", icon=make_icon("arrow-left", C.INK_2), on_click=self._go_back)
        f.addWidget(self.back_button)
        self.attach_all_button = button("Attach all CAD", on_click=lambda: self.parts_page.set_all_attach(True))
        self.attach_none_button = button("Clear CAD", variant="ghost", on_click=lambda: self.parts_page.set_all_attach(False))
        f.addWidget(self.attach_all_button)
        f.addWidget(self.attach_none_button)
        f.addSpacing(10)
        self.footer_info = label("", "muted")
        f.addWidget(self.footer_info)
        f.addStretch(1)
        self.cancel_button = button("Cancel", size="lg", variant="ghost", on_click=self.reject)
        f.addWidget(self.cancel_button)
        self.secondary_button = button("", size="lg")
        self.secondary_button.clicked.connect(self._on_secondary)
        f.addWidget(self.secondary_button)
        self.primary_button = button("", variant="primary", size="lg")
        self.primary_button.clicked.connect(self._on_primary)
        f.addWidget(self.primary_button)
        # kept for compatibility with the previous API
        self.push_button = self.primary_button
        right.addWidget(footer)

        user = config.username or ""
        conn_text = f"Connected · {host} · {config.db}" if status.ok or odoo_fields else f"Not connected · {host}"
        self.status_bar = ConnectionStatusBar(conn_text, user)
        if not (status.ok or odoo_fields):
            self.status_bar.dot.color = C.RED
        self.status_bar.log_button.clicked.connect(self._open_log)
        right.addWidget(self.status_bar)

        self._show_page(PAGE_PARTS)

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def _show_page(self, page: int):
        self.stack.setCurrentIndex(page)
        if page == PAGE_SUMMARY:
            self._refresh_summary()
        if page == PAGE_PARTS:
            timer = getattr(self, "_rules_refresh_timer", None)
            if timer is not None:
                timer.stop()         # refresh_detail below covers it
            self.parts_page.refresh_detail()
        if page == PAGE_RULES:
            self.rules_page.refresh()
        self._update_sidebar()
        self._update_footer()

    def _on_step_clicked(self, step: int):
        page = PAGE_FOR_STEP.get(step)
        if page is not None:
            self._show_page(page)

    def _go_back(self):
        page = self.stack.currentIndex()
        if page in (PAGE_SUMMARY, PAGE_MAPPING, PAGE_RULES):
            self._show_page(PAGE_PARTS)

    def _on_secondary(self):
        page = self.stack.currentIndex()
        if page == PAGE_PARTS:
            self._show_page(PAGE_MAPPING)
        elif page == PAGE_MAPPING:
            self.mapping_page.save()
        elif page == PAGE_RULES:
            self._show_page(PAGE_MAPPING)

    def _on_primary(self):
        page = self.stack.currentIndex()
        if page == PAGE_RULES:
            self.rules_page.flush()
            self._show_page(PAGE_PARTS)
        elif page in (PAGE_PARTS, PAGE_MAPPING):
            self._show_page(PAGE_SUMMARY)
        else:
            self.on_push_clicked()

    def _update_sidebar(self):
        page = self.stack.currentIndex()
        active = STEP_FOR_PAGE.get(page, STEP_REVIEW)
        done = {STEP_CONNECT, STEP_SCAN}
        if self.mapping_page.mapped_count() and not self.mapping_page.is_dirty():
            done.add(STEP_MAP)
        if page == PAGE_SUMMARY:
            done.add(STEP_REVIEW)
        self.sidebar.set_active(active, done)
        mp = self.mapping_page
        map_sub = f"{mp.mapped_count()} properties mapped"
        if mp.is_dirty():
            map_sub = "Unsaved changes"
        self.sidebar.items[STEP_MAP].set_subtitle(map_sub)
        n_rules = self.rules_page.enabled_count()
        rules_sub = f"{n_rules} rule{'s' if n_rules != 1 else ''} on" if n_rules else "Optional"
        if n_rules and self.rules_page.problems():
            rules_sub += " · incomplete"
        self.sidebar.items[STEP_RULES].set_subtitle(rules_sub)
        if n_rules and not self.rules_page.problems():
            done.add(STEP_RULES)
            self.sidebar.set_active(active, done)
        c = self.parts_page.counts()
        rev_sub = f"{c['issue_parts']} parts with issues" if c["issue_parts"] else "No issues"
        self.sidebar.items[STEP_REVIEW].set_subtitle(rev_sub)

    def _update_footer(self):
        page = self.stack.currentIndex()
        on_parts = page == PAGE_PARTS
        self.back_button.setVisible(not on_parts)
        self.attach_all_button.setVisible(on_parts)
        self.attach_none_button.setVisible(on_parts)
        n_cad = len(self.parts_page.attachment_keys())
        c = self.parts_page.counts()
        if page == PAGE_PARTS:
            info = f"{c['unique']} products · {n_cad} CAD file{'s' if n_cad != 1 else ''} to attach"
            if c.get("edited"):
                info += f" · {c['edited']} edited in review"
            self.footer_info.setText(info)
            self.secondary_button.setText("Field mapping")
            self.secondary_button.setVisible(True)
            self.primary_button.setText("Continue to summary")
            self.primary_button.setIcon(make_icon("arrow-right", "#FFFFFF"))
        elif page == PAGE_RULES:
            n = self.rules_page.enabled_count()
            self.footer_info.setText(f"{n} rule{'s' if n != 1 else ''} switched on · saved automatically")
            self.secondary_button.setText("Field mapping")
            self.secondary_button.setVisible(True)
            self.primary_button.setText("Continue to review")
            self.primary_button.setIcon(make_icon("arrow-right", "#FFFFFF"))
        elif page == PAGE_MAPPING:
            self.footer_info.setText("")
            self.secondary_button.setText("Save mapping")
            self.secondary_button.setVisible(True)
            self.primary_button.setText("Continue to summary")
            self.primary_button.setIcon(make_icon("arrow-right", "#FFFFFF"))
        else:
            self.footer_info.setText("Nothing is written until you push.")
            self.secondary_button.setVisible(False)
            n = c["unique"]
            self.primary_button.setText(f"Push {n} product{'s' if n != 1 else ''} to Odoo")
            self.primary_button.setIcon(make_icon("upload", "#FFFFFF"))
        self.primary_button.setLayoutDirection(Qt.RightToLeft if page != PAGE_SUMMARY else Qt.LeftToRight)

    def _refresh_summary(self):
        self.summary_page.refresh(
            self.root_row,
            self.odoo_status,
            self.mapping_page.effective_mapping(),
            self.parts_page.attached_rows(),
            self.mapping_page.is_dirty(),
            self.assembly.part_number or self.assembly.filename,
            self.mapping_page.effective_options(),
        )

    def _on_rules_changed(self):
        # Cheap parts now; the Review page (every row + the part editor) is
        # rebuilt once typing pauses - it used to rebuild on every key press.
        self._update_sidebar()
        self._update_footer()
        if not hasattr(self, "_rules_refresh_timer"):
            self._rules_refresh_timer = QTimer(self)
            self._rules_refresh_timer.setSingleShot(True)
            self._rules_refresh_timer.setInterval(300)
            self._rules_refresh_timer.timeout.connect(self._apply_rules_change)
        self._rules_refresh_timer.start()

    def _apply_rules_change(self):
        self.parts_page.refresh_detail()
        if self.stack.currentIndex() == PAGE_SUMMARY:
            self._refresh_summary()

    def _on_mapping_saved(self):
        self.rules_page.refresh()
        self.parts_page.refresh_detail()
        self._update_sidebar()
        if self.stack.currentIndex() == PAGE_SUMMARY:
            self._refresh_summary()

    def _preview_parts(self):
        """Unique parts (with their own custom properties) for the
        mapping preview's part selector."""
        out = []
        for r in unique_rows(self.root_row):
            code = r.part_number or r.filename or ""
            desc = r.description or ""
            out.append({
                "label": f"{code} - {desc}" if desc and desc != code else code or "(no part number)",
                "part_number": r.part_number,
                "description": r.description,
                "cost": (r.extra or {}).get("Cost", ""),
                "props": dict(r.props or {}),
            })
        return out

    def _load_odoo_fields(self):
        """Live product field list for the mapping page's Refresh button
        (new connection each time, so it also works after a dropped link)."""
        odoo = self.sync_service.test_connection(self.config)
        return odoo.list_writable_fields("product.template", raise_errors=True)

    def _save_mapping_from_summary(self):
        self.mapping_page.save()

    def _open_log(self):
        folder = os.path.dirname(str(LOG_PATH))
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        else:
            QMessageBox.information(self, "Log file", f"Diagnostic log:\n\n{LOG_PATH}")

    def _collect_attachment_keys(self) -> set:
        """NodeKey set for every row ticked in the CAD column (the
        top-level row is the assembly's own file). Matches the
        (path.lower(), configuration.lower()) key odoo_sync_service uses."""
        return set(self.parts_page.attachment_keys())

    def reject(self):
        if self._pushing:
            return  # Esc / close while pushing: use Cancel in the progress window
        if self._pending_result is not None:
            self._show_pending_result()
            return
        if self.mapping_page.is_dirty():
            answer = QMessageBox.question(
                self,
                "Unsaved field mapping",
                "You changed the field mapping but did not save it. Save before closing?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if answer == QMessageBox.Cancel:
                return
            if answer == QMessageBox.Save and not self.mapping_page.save():
                return
        super().reject()

    # ------------------------------------------------------------------
    # Push flow (runs synchronously on main thread with processEvents)
    # ------------------------------------------------------------------

    def _set_busy(self, busy: bool):
        for w in (self.primary_button, self.secondary_button, self.cancel_button, self.back_button,
                  self.attach_all_button, self.attach_none_button):
            w.setEnabled(not busy)
        # Browsing stays possible while pushing; editing does not (the
        # push reads the saved mapping for every product).
        self.mapping_page.setEnabled(not busy)
        self.parts_page.set_locked(busy)

    def on_push_clicked(self):
        if not self.assembly.children and not self.assembly.is_part:
            QMessageBox.warning(self, "Empty Assembly", "The assembly has no components to push.")
            return

        if self.mapping_page.is_dirty():
            answer = QMessageBox.question(
                self,
                "Unsaved field mapping",
                "The push uses the saved field mapping. Save your changes first?",
                QMessageBox.Save | QMessageBox.Ignore | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if answer == QMessageBox.Cancel:
                return
            if answer == QMessageBox.Save and not self.mapping_page.save():
                return

        # Rules are saved automatically; make sure a pending save is written.
        if not self.rules_page.flush():
            return
        rule_problems = self.rules_page.problems()
        if rule_problems:
            answer = QMessageBox.question(
                self,
                "Incomplete rules",
                "Some switched-on rules are incomplete and will do nothing:\n\n"
                + "\n".join(f"• {p}" for p in rule_problems[:6])
                + "\n\nPush anyway?",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if answer != QMessageBox.Yes:
                self._show_page(PAGE_RULES)
                return

        # Block the push while the SAVED mapping would damage products
        # (e.g. a text property mapped to 'Active' archives all of them).
        problems = [i for i in self.mapping_page.mapping_issues() if i.level == "error"]
        if problems:
            log.warning("Push blocked by mapping problems: %s", "; ".join(map(str, problems)))
            QMessageBox.warning(
                self,
                "Fix the field mapping first",
                "The saved field mapping has problems that would create wrong products in Odoo:\n\n"
                + "\n".join(f"• {i}" for i in problems[:6])
                + ("\n…" if len(problems) > 6 else "")
                + "\n\nChange these rows on the Field mapping page (or set them to "
                "'Ignore - do not sync'), save, and push again.",
            )
            self._show_page(PAGE_MAPPING)
            return

        log.info(
            "Push clicked: assembly=%s, %d top-level components",
            self.assembly.filename,
            len(self.assembly.children),
        )
        self._set_busy(True)

        app = QApplication.instance()
        name = self.assembly.part_number or "assembly"

        # Download-manager style progress window: its own taskbar button
        # (title = live %), minimizes on its own, and does NOT block this
        # window - which stays browsable (read-only) and updates live.
        progress = ProgressDialog(f"Pushing {name} to Odoo", self.icon, self)
        progress.set_modeless(True)
        progress.set_status("Preparing…")
        progress.set_progress(0, 0)  # start in indeterminate/busy mode
        progress.set_steps(["Connect & prepare", "Create / update products", "Build Bills of Materials"])
        progress.set_active_step(0)
        # One product/BOM at a time, nothing is rolled back -> safe to cancel.
        progress.enable_cancel(True)
        # Minimize = collapse into the strip at the bottom of THIS window
        # (not the Windows taskbar); click the strip to open it again.
        progress.set_minimize_handler(self._show_dock, self._dock_global_rect)
        progress.background_hint.setText("")
        rows = unique_rows(self.root_row)
        by_code = {}
        for r in rows:
            by_code.setdefault(r.part_number, r)
        items = [(f"p:{code}", code, r.description or "") for code, r in by_code.items()]
        items += [(f"b:{r.part_number}", r.part_number, "Bill of Materials") for r in rows if r.is_assembly]
        progress.set_items(items)
        self._progress = progress
        self._pushing = True
        self._set_busy(True)

        # Only reveal the window if the push is still running after 250ms
        # (avoids a flash for tiny BOMs).
        progress.show_after_delay(app, delay_ms=250)

        self._push_name = name

        # Grab the Inventor COM application for the image exporter's
        # last-resort fallback - must be done on the UI thread. The push
        # itself runs on a worker thread; that one Inventor call is sent
        # back to this thread (see push_worker.MainThreadInvoker).
        cad_app = None
        try:
            cad_app = self.source_resolver.connector.connect()
        except Exception as exc:
            log.warning("Inventor app not available for image export: %s", exc)

        attachment_keys = self._collect_attachment_keys()
        log.info("Push clicked: %d part(s) ticked for CAD attachment", len(attachment_keys))
        review_edits = self.parts_page.edits_snapshot()
        if review_edits:
            log.info("Push clicked: %d part(s) with values edited in the review", len(review_edits))

        if self._invoker is None:
            self._invoker = MainThreadInvoker()
        set_main_thread_invoker(self._invoker)

        config, assembly, sync = self.config, self.assembly, self.sync_service
        cancel_check = progress.is_cancel_requested

        def push_fn(progress_cb):
            return sync.push_selected_bom(
                config=config,
                assembly=assembly,
                selection=None,
                cad_app=cad_app,
                progress_cb=progress_cb,
                attachment_keys=attachment_keys,
                cancel_check=cancel_check,
                review_edits=review_edits,
            )

        # Background thread: the UI stays responsive (no more lag while
        # an XML-RPC call is in flight).
        self._push_thread, self._push_worker = start_push_thread(
            self, push_fn, self._on_push_progress, self._on_push_finished)

    def _on_push_progress(self, text: str, current: int, total: int):
        progress = self._progress
        if progress is None:
            return
        name = self._push_name
        progress.set_status(text)
        progress.set_progress(current, total)
        phase = _push_phase(text)
        if phase >= 3:
            progress.mark_all_done()
        else:
            progress.set_active_step(phase)
        self._track_item(progress, self.odoo_status, text)
        pct = progress.percent()
        if self._dock_holder.isVisible():
            self.push_dock.update_state(f"Pushing {name} to Odoo", text, pct)
        if self.tray_icon is not None:
            self.tray_icon.setToolTip(
                f"Pushing {name} to Odoo" + (f" - {pct}%" if pct is not None else "") + "\nClick to show"
            )

    def _on_push_finished(self, result, error_text: str):
        app = QApplication.instance()
        progress = self._progress
        self._push_thread = None
        self._push_worker = None
        set_main_thread_invoker(None)

        was_minimized = False
        if progress is not None:
            progress.mark_remaining("not_sent")
            was_minimized = progress.is_minimized()
            progress.finish(app, min_visible_ms=400)
        self._progress = None

        if result is not None:
            log.info(
                "push result: success=%s cancelled=%s bom_id=%s boms=%s created=%s updated=%s "
                "skipped=%s images=%s attachments=%s",
                result.success, result.cancelled, result.bom_id, result.total_boms_created,
                result.created_products, result.updated_products, result.skipped_products,
                result.images_synced, result.attachments_synced,
            )
            if not result.success and not result.cancelled:
                log.error("push failed: %s", "\n".join(result.errors))

        self._pushing = False
        self._hide_dock()
        if self.tray_icon is not None:
            self.tray_icon.setToolTip("Inventor to Odoo")

        if self.history is not None:
            try:
                self.history.add(entry_from_result(self.assembly, result, error_text, self.config.db))
            except Exception as exc:
                log.warning("could not write push history: %s", exc)

        # Re-read the real state from Odoo, so what was actually created
        # (also after a cancel or a partial failure) shows up right away.
        self.refresh_odoo_status()

        if was_minimized or self.isMinimized():
            QApplication.alert(self, 0)
            self._notify_background_finished(result, error_text)
        if self.isMinimized():
            # Don't pop a dialog over whatever the user is doing - the
            # result opens as soon as this window is restored.
            self._pending_result = (result, error_text)
            return
        self._show_push_result(result, error_text)

    def wait_for_push(self, timeout_ms: int = 20000) -> bool:
        """Keep the UI alive until a running push thread has stopped
        (used when quitting). Returns True if it stopped in time."""
        import time

        thread = self._push_thread
        if thread is None:
            return True
        end = time.monotonic() + timeout_ms / 1000
        app = QApplication.instance()
        while thread.isRunning() and time.monotonic() < end:
            app.processEvents()      # lets the worker's UI-thread calls run
            time.sleep(0.02)
        return not thread.isRunning()

    # ------------------------------------------------------------------
    # Hooks for the tray (panel / menu)
    # ------------------------------------------------------------------
    def push_state(self):
        """dict(title, status, percent) while a push runs, else None."""
        progress = self._progress
        if not self._pushing or progress is None:
            return None
        return {
            "title": f"Pushing {self.assembly.part_number or 'assembly'} to Odoo",
            "status": progress.status_label.text(),
            "percent": progress.percent(),
        }

    def cancel_push(self):
        if self._progress is not None:
            self._progress._on_cancel_clicked()
            self.push_dock.set_cancelling()

    def open_page(self, name: str):
        pages = {"parts": PAGE_PARTS, "mapping": PAGE_MAPPING, "rules": PAGE_RULES, "summary": PAGE_SUMMARY}
        if name in pages:
            self._show_page(pages[name])

    # ------------------------------------------------------------------
    # Live status
    # ------------------------------------------------------------------
    def _track_item(self, progress, status: OdooStatus, text: str):
        m = _PUSH_LINE.match(text or "")
        if not m:
            return
        kind, verb, code = m.group(1), (m.group(2) or ""), m.group(3)
        key = ("p:" if kind == "Product" else "b:") + code
        if kind == "Product":
            if verb == "":
                progress.set_item_state(key, "working")
                self.parts_page.mark_part(code, "sending")
            elif verb == "done":
                if progress.item_state(key) != "failed":
                    progress.set_item_state(key, "updated" if status.base_status(code) == "update" else "created")
                    status.pushed.add(code)
                    status.failed.discard(code)
                    self.parts_page.mark_part(code, "synced")
            elif verb == "FAILED":
                progress.set_item_state(key, "failed", text)
                status.failed.add(code)
                self.parts_page.mark_part(code, "failed")
        else:
            state = {"": "working", "done": "done", "skipped": "skipped", "FAILED": "failed"}[verb]
            progress.set_item_state(key, state, text if state in ("skipped", "failed") else "")

    def refresh_odoo_status(self):
        """Re-read which products exist in Odoo (one search_read) and keep
        this window's session markers (synced / failed)."""
        old = self.odoo_status
        try:
            odoo = self.sync_service.test_connection(self.config)
            codes = self.parts_page.effective_codes()
            fresh = lookup_odoo_status(self.sync_service, odoo, codes)
        except Exception as exc:
            fresh = OdooStatus(ok=False, error=str(exc))
        if not fresh.ok and old.ok:
            log.warning("Odoo status refresh failed, keeping previous: %s", fresh.error)
            fresh = old
        fresh.pushed = set(old.pushed)
        fresh.failed = set(old.failed)
        self.odoo_status = fresh
        self.parts_page.set_odoo_status(fresh)
        self._update_sidebar()
        self._update_footer()
        if self.stack.currentIndex() == PAGE_SUMMARY:
            self._refresh_summary()

    def _show_dock(self):
        progress = self._progress
        if progress is None:
            return
        self.push_dock.update_state(f"Pushing {self.assembly.part_number or 'assembly'} to Odoo",
                                    progress.status_label.text(), progress.percent())
        if progress.is_cancel_requested():
            self.push_dock.set_cancelling()
        self._dock_holder.setVisible(True)
        self.raise_()
        self.activateWindow()

    def _dock_global_rect(self):
        from PySide6.QtCore import QRect

        if not self._dock_holder.isVisible():
            return None
        dock = self.push_dock
        return QRect(dock.mapToGlobal(dock.rect().topLeft()), dock.size())

    def _hide_dock(self):
        self._dock_holder.setVisible(False)

    def _restore_progress(self):
        if self._progress is not None:
            self._progress.restore()     # grows out of the strip (needs it visible)
            QTimer.singleShot(120, self._hide_dock)

    def _notify_background_finished(self, result, error_text: str):
        if self.tray_icon is None:
            return
        from PySide6.QtWidgets import QSystemTrayIcon

        if result is None or (not result.success and not result.cancelled):
            title, body, kind = "Push to Odoo failed", "Click to see the details.", QSystemTrayIcon.Critical
        elif result.cancelled:
            title, body, kind = "Push cancelled", "Click to see what was sent.", QSystemTrayIcon.Information
        else:
            skipped = f", {result.skipped_products} skipped" if result.skipped_products else ""
            title = "Push to Odoo completed"
            body = (f"{self.assembly.part_number}: {result.created_products} created, "
                    f"{result.updated_products} updated{skipped}. Click to open.")
            kind = QSystemTrayIcon.Warning if (result.errors or result.skipped_products) else QSystemTrayIcon.Information
        self.tray_icon.showMessage(title, body, kind, 8000)

    def restore_from_background(self):
        """Bring the window back (taskbar / tray click) - the progress
        window while a push is running."""
        if self._progress is not None:
            self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
            self.show()
            self._restore_progress()
            return
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if (event.type() == QEvent.WindowStateChange and self._pending_result is not None
                and not self.isMinimized()):
            QTimer.singleShot(150, self._show_pending_result)

    def _show_pending_result(self):
        if self._pending_result is None or self.isMinimized():
            return
        result, error_text = self._pending_result
        self._pending_result = None
        self._show_push_result(result, error_text)

    def _show_push_result(self, result, error_text: str):
        dialog = PushResultDialog(
            result, self.config.odoo_url, self.icon, error_text, self,
            create_vendors=lambda missing: self.sync_service.create_missing_vendors(self.config, missing),
            create_materials=lambda missing: self.sync_service.create_missing_materials(self.config, missing),
            create_workcenters=lambda missing: self.sync_service.create_missing_workcenters(self.config, missing))
        dialog.exec()
        self._set_busy(False)

        if dialog.kind == "ok":
            self.accept()

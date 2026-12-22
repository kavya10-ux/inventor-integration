from __future__ import annotations

import os
import sys
import traceback
from urllib.parse import urlparse
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon

from .cad_reader import (
    AssemblyReadCancelled,
    CadSourceResolver,
    InventorBomReader,
    InventorConnector,
)
from .config_service import ConfigService
from .field_mapping_service import FieldMappingService
from .theme import build_stylesheet
from . import autostart
from .history_service import PushHistory, describe, when
from .tray_panel import AboutDialog, TrayPanel, populate_context_menu
from .login_dialog import OdooLoginDialog
from .logger import LOG_PATH, get_logger
from .models import AppConfig, AssemblyDocument
from .odoo_sync_service import OdooSyncService
from .splash import SplashProgress
from .review_dialog import AssemblyReviewDialog
from .selection_service import BomSelectionService


log = get_logger()


# The Odoo "O" mark, cropped from the official wordmark logo down to just
# the round purple glyph so it works as a square tray/taskbar icon. Lives
# next to this module so it's found the same way whether running from
# source or from the frozen PyInstaller exe (see build_tray_exe.py, which
# bundles it as a data file at the same relative path).
_ODOO_ICON_PATH = Path(__file__).resolve().parent / "odoo_icon.png"
# aktiv mark (dots from the official logo) - app, taskbar and tray icon.
# The .ico carries hand-sized 16..256 px images, so small sizes stay crisp.
_AKTIV_ICON_PATHS = [
    Path(__file__).resolve().parent / "aktiv_icon.ico",
    Path(__file__).resolve().parent / "aktiv_icon.png",
]


def build_app_stylesheet() -> str:
    """Application-wide Qt Style Sheet - see theme.py (aktiv indigo).

    Must be called after the QApplication exists: the checkbox / chevron
    indicator images are drawn at runtime and cached in the temp folder,
    so nothing extra has to be bundled by the PyInstaller build.
    """
    return build_stylesheet()


def _draw_fallback_icon() -> QIcon:
    """Programmatically-drawn placeholder, only used if odoo_icon.png is
    missing (e.g. a custom/stripped-down build) so the app never crashes
    for lack of an icon file."""
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#c7673b"))
    painter.drawRoundedRect(QRectF(4, 4, size - 8, size - 8), 18, 18)
    painter.setBrush(QColor("#f7ead9"))
    painter.drawRoundedRect(QRectF(12, 12, size - 24, size - 24), 12, 12)
    pen = QPen(QColor("#234e52"))
    pen.setWidth(4)
    painter.setPen(pen)
    painter.drawLine(20, 24, 44, 24)
    painter.drawLine(20, 32, 44, 32)
    painter.drawLine(20, 40, 35, 40)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#2a9d8f"))
    painter.drawEllipse(QRectF(38, 38, 16, 16))
    ok_pen = QPen(QColor("white"))
    ok_pen.setWidth(3)
    painter.setPen(ok_pen)
    painter.drawLine(42, 46, 45, 49)
    painter.drawLine(45, 49, 51, 42)
    painter.end()
    return QIcon(pixmap)


def build_app_icon() -> QIcon:
    # Hand-sized PNGs first (every size crisp, no ICO decoding involved).
    icons_dir = Path(__file__).resolve().parent / "icons"
    sized = sorted(icons_dir.glob("aktiv_icon_*.png")) if icons_dir.is_dir() else []
    if sized:
        icon = QIcon()
        for p in sized:
            icon.addFile(str(p))
        if not icon.isNull():
            return icon
    for path in _AKTIV_ICON_PATHS:
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    if _ODOO_ICON_PATH.exists():
        icon = QIcon(str(_ODOO_ICON_PATH))
        if not icon.isNull():
            return icon
    return _draw_fallback_icon()


def _set_cloaked(widget, cloaked: bool) -> bool:
    """Hide/reveal a top-level window via DWM cloaking (Windows 8+): a
    cloaked window is shown and painted normally but not displayed.
    Returns True on success; does nothing elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        hwnd = ctypes.c_void_p(int(widget.winId()))
        value = ctypes.c_int(1 if cloaked else 0)
        DWMWA_CLOAK = 13
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        return dwm.DwmSetWindowAttribute(hwnd, DWMWA_CLOAK, ctypes.byref(value), ctypes.sizeof(value)) == 0
    except Exception:
        return False


class OdooPrefetch:
    """Odoo login + product field list on a background thread, so it runs
    in parallel with the (slow) Inventor read."""

    def __init__(self, sync_service, config):
        import threading

        self._sync, self._config = sync_service, config
        self.result: dict = {}
        self._thread = threading.Thread(target=self._run, name="odoo-prefetch", daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        import time as _t

        t0 = _t.monotonic()
        try:
            odoo = self._sync.test_connection(self._config)
        except Exception as exc:
            self.result = {"auth_error": str(exc)}
            return
        out = {"odoo": odoo}
        try:
            out["fields"] = odoo.list_writable_fields("product.template")
        except Exception as exc:
            out["fields"], out["fields_error"] = {}, str(exc)
        self.result = out
        log.info("Odoo prefetch done in %.1fs (parallel to the CAD read)", _t.monotonic() - t0)

    def wait(self, app, timeout: float = 60.0) -> dict:
        import time as _t

        end = _t.monotonic() + timeout
        while self._thread.is_alive() and _t.monotonic() < end:
            app.processEvents()
            _t.sleep(0.02)
        if self._thread.is_alive():
            return {}
        return self.result


class TrayApplication(QMainWindow):
    def __init__(self):
        super().__init__()
        self.hide()
        self.icon = build_app_icon()
        self.setWindowIcon(self.icon)
        # Store config next to the exe (when frozen) or next to the source
        # file (when run from source). Using __file__ alone would place it
        # inside the PyInstaller _MEIPASS temp folder, losing credentials
        # on every exit.
        if getattr(sys, "frozen", False):
            config_dir = Path(sys.executable).resolve().parent
        else:
            config_dir = Path(__file__).resolve().parent
        self.config_dir = config_dir
        self.history = PushHistory(config_dir / "push_history.json")
        config_path = config_dir / "odoo_tray_config.json"
        mapping_path = config_dir / "field_mapping.json"
        log.info("Using config file: %s", config_path)
        log.info("Using field mapping file: %s", mapping_path)
        self.config_service = ConfigService(config_path)
        self.mapping_service = FieldMappingService(mapping_path)
        self.sync_service = OdooSyncService(self.config_service, self.mapping_service)
        self.source_resolver = CadSourceResolver(InventorConnector(), InventorBomReader())
        self.selection_service = BomSelectionService()

        self._busy = False  # reentrancy guard
        # Window of the flow currently running (CAD-read progress or the
        # review dialog) - a tray click while busy brings it back instead
        # of starting a second run.
        self._active_window = None
        self._handoff_splash = None

        self.tray_icon = QSystemTrayIcon(self.icon, self)
        self.tray_icon.setToolTip("Inventor Connector")
        self.tray_icon.activated.connect(self.on_tray_clicked)
        self.tray_icon.messageClicked.connect(self._restore_active_window)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(lambda: populate_context_menu(self.menu, self))
        self.tray_icon.setContextMenu(self.menu)
        self.panel = TrayPanel(self)
        self.tray_icon.show()
        log.info("Tray application initialized. Log file: %s", LOG_PATH)

    def start(self):
        # This window is never meant to be visible - it only exists to
        # host the QSystemTrayIcon and act as a stable parent. The
        # original code called self.show() here (then immediately
        # self.hide()), which is exactly what was causing an empty window
        # to flash on screen for a frame at startup, every time you ran
        # the app. QSystemTrayIcon.show() (called in __init__ above)
        # works fine on its own without this window ever being shown, so
        # there's nothing to do here.
        pass

    # ------------------------------------------------------------------
    # Tray UI: left-click flyout, double-click = process, right-click menu
    # ------------------------------------------------------------------

    def on_tray_clicked(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.panel.hide()
            if self._busy:
                self._restore_active_window()
            else:
                self.process_active()
        elif reason == QSystemTrayIcon.Trigger:
            if self.panel.isVisible():
                self.panel.hide()
            else:
                self.panel.popup_near(self.tray_icon.geometry())

    # --- data for tray_panel -------------------------------------------
    def status_info(self) -> dict:
        config = self.config_service.load_config()
        return {
            "configured": self.config_service.has_valid_odoo_config(config),
            "db": config.db,
            "host": urlparse(config.odoo_url).netloc or config.odoo_url,
            "user": config.username,
        }

    def active_document(self):
        """Title/path of the document open in Inventor, or None. Uses a
        plain late-bound connection (no type-library build) so it stays
        fast; never starts Inventor."""
        try:
            import pythoncom

            from .cad_reader import get_running_inventor

            pythoncom.CoInitialize()
            app = get_running_inventor()
            if app is None:
                return None
            doc = app.ActiveDocument
            if doc is None:
                return None

            path = str(doc.FullFileName or "")
            title = os.path.basename(path) if path else (str(doc.DisplayName or "") or "Untitled")
            doc_type = int(doc.DocumentType)
            # DocumentTypeEnum: 12290 part, 12291 assembly, 12292 drawing
            kind = {12290: "part", 12291: "assembly", 12292: "drawing"}.get(doc_type, "other")
            return {"title": title, "path": path, "kind": kind,
                    "is_assembly": kind == "assembly", "supported": kind in ("part", "assembly")}
        except Exception:
            return None

    def push_state(self):
        window = self._active_window
        fn = getattr(window, "push_state", None) if window is not None else None
        return fn() if fn else None

    def is_busy(self) -> bool:
        return self._busy

    # --- actions ---------------------------------------------------------
    def process_active(self):
        self.start_process("active")

    def open_assembly_file(self, path: str = ""):
        if self._busy:
            self._restore_active_window()
            return
        if not path:
            recent = self.history.recent_assemblies(1)
            start_dir = os.path.dirname(recent[0]["path"]) if recent else ""
            path, _ = QFileDialog.getOpenFileName(
                None, "Open Inventor part or assembly", start_dir,
                "Inventor parts and assemblies (*.iam *.ipt *.IAM *.IPT);;"
                "Assemblies (*.iam *.IAM);;Parts (*.ipt *.IPT)"
            )
            if not path:
                return
        self.start_process("mapped", os.path.normpath(path))

    def open_field_mapping(self):
        self.start_process("active", initial_page="mapping")

    def open_log_folder(self):
        folder = os.path.dirname(str(LOG_PATH))
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        else:
            self._show_log_location()

    def show_about(self):
        dlg = AboutDialog(self.icon, str(LOG_PATH), str(self.config_dir))
        self._bring_to_front(dlg)
        dlg.exec()

    def show_running(self):
        self._restore_active_window()

    def cancel_push(self):
        window = self._active_window
        fn = getattr(window, "cancel_push", None) if window is not None else None
        if fn:
            fn()

    def set_autostart(self, enabled: bool):
        if not autostart.set_enabled(enabled):
            QMessageBox.warning(None, "Start with Windows", "Could not change the Windows start-up setting.")

    # "Create missing raw materials automatically" (tray menu > Settings).
    def material_auto_create(self) -> bool:
        try:
            return self.mapping_service.load_options().get("missing_material") == "create"
        except Exception:
            return False

    def set_material_auto_create(self, enabled: bool):
        if enabled and not self.material_auto_create():
            answer = QMessageBox.question(
                None, "Create missing raw materials automatically?",
                "Raw materials that don't exist in Odoo will be created as storable, purchasable products "
                "during push (in the unit given in Inventor).\n\n"
                "Check spellings in Inventor first - “CHAPA 3mm” and “CHAPA 3 mm” would become two "
                "different products.\n\nTurn this on?")
            if answer != QMessageBox.Yes:
                return
        try:
            self.mapping_service.save_options({"missing_material": "create" if enabled else "warn"})
            log.info("missing material mode set to %s", "create" if enabled else "warn")
        except Exception as exc:
            QMessageBox.warning(None, "Create missing raw materials", f"Could not save the setting:\n{exc}")

    # "Create missing vendors automatically" (tray menu > Settings).
    # Saved next to the field mapping; read by the push.
    def vendor_auto_create(self) -> bool:
        try:
            return self.mapping_service.load_options().get("missing_vendor") == "create"
        except Exception:
            return False

    def set_vendor_auto_create(self, enabled: bool):
        if enabled and not self.vendor_auto_create():
            answer = QMessageBox.question(
                None, "Create missing vendors automatically?",
                "Vendors that don't exist in Odoo will be created as supplier companies during push.\n\n"
                "Check spellings in Inventor first - “Aceros Norte” and “Aceros del Norte” would become "
                "two different vendors.\n\nTurn this on?")
            if answer != QMessageBox.Yes:
                return
        try:
            self.mapping_service.save_options({"missing_vendor": "create" if enabled else "warn"})
            log.info("missing vendor mode set to %s", "create" if enabled else "warn")
        except Exception as exc:
            QMessageBox.warning(None, "Create missing vendors", f"Could not save the setting:\n{exc}")

    # "Create missing work centers automatically" (tray menu > Settings).
    # Saved next to the field mapping; read by the push (BoM operations).
    def workcenter_auto_create(self) -> bool:
        try:
            return self.mapping_service.load_options().get("missing_workcenter") == "create"
        except Exception:
            return False

    def set_workcenter_auto_create(self, enabled: bool):
        if enabled and not self.workcenter_auto_create():
            answer = QMessageBox.question(
                None, "Create missing work centers automatically?",
                "Work centers used by BoM operations that don't exist in Odoo will be created during push "
                "(with Odoo's default working hours and capacity).\n\n"
                "Check spellings in Inventor first - “Laser” and “Láser” would become two different "
                "work centers.\n\nTurn this on?")
            if answer != QMessageBox.Yes:
                return
        try:
            self.mapping_service.save_options({"missing_workcenter": "create" if enabled else "warn"})
            log.info("missing work center mode set to %s", "create" if enabled else "warn")
        except Exception as exc:
            QMessageBox.warning(None, "Create missing work centers", f"Could not save the setting:\n{exc}")

    def show_last_push(self, entry: dict):
        text, _kind, summary = describe(entry)
        lines = [
            f"{entry.get('part_number')}  ({entry.get('filename')})",
            f"{when(entry)} · {text}",
            f"{summary}, {entry.get('boms', 0)} BoMs, {entry.get('skipped', 0)} skipped",
        ]
        if entry.get("error"):
            lines.append(f"\n{entry['error']}")
        QMessageBox.information(None, "Last push", "\n".join(lines))

    def quit_app(self):
        if self.push_state():
            answer = QMessageBox.question(
                None, "Exit", "A push to Odoo is still running. Cancel it and exit?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
            self.cancel_push()
            # The push runs on a background thread - let it stop at the
            # next safe point before the process exits.
            window = self._active_window
            waiter = getattr(window, "wait_for_push", None)
            if waiter is not None:
                waiter(20000)
        QApplication.instance().quit()

    def _restore_active_window(self):
        window = self._active_window
        if window is None:
            return
        restore = getattr(window, "restore_from_background", None) or getattr(window, "restore", None)
        if restore is not None:
            restore()
        else:
            self._bring_to_front(window)

    def _show_log_location(self):
        # parent=None here too - see the taskbar-visibility note in
        # _read_cad_with_progress().
        QMessageBox.information(
            None,
            "Log File",
            f"Diagnostic log is written to:\n\n{LOG_PATH}",
        )

    # ------------------------------------------------------------------
    # Linear flow: login → read CAD (progress) → review → push → done
    # ------------------------------------------------------------------

    def start_process(self, source_mode: str = "active", path: str = "", initial_page=None):
        """Entry point: ensure login, then run the CAD read synchronously
        with a visible progress dialog, then open the review dialog.

        source_mode "active" reads the document open in Inventor,
        "mapped" opens ``path`` in Inventor first.
        """
        if isinstance(source_mode, bool):  # connected to a Qt signal
            source_mode = "active"
        self.panel.hide()
        if self._busy:
            log.info("start_process ignored – already busy")
            return
        self._busy = True
        try:
            log.info("start_process: begin")
            # Saved credentials: log in to Odoo (and fetch the product
            # field list) on a background thread WHILE Inventor is being
            # read, instead of one after the other. Only a missing config
            # asks for a login up front.
            config = self.config_service.load_config()
            if not self.config_service.has_valid_odoo_config(config):
                config = self._ensure_logged_in()
                if config is None:
                    log.info("start_process: user cancelled login")
                    return
            prefetch = OdooPrefetch(self.sync_service, config)
            prefetch.start()

            assembly = self._read_cad_with_progress(source_mode, path)
            if assembly is None:
                return
            log.info(
                "start_process: CAD read OK, %d top-level components",
                len(assembly.children),
            )

            prefetched = prefetch.wait(QApplication.instance())
            if prefetched.get("auth_error"):
                self._close_handoff_splash()
                log.warning("Stored Odoo credentials failed: %s", prefetched["auth_error"])
                QMessageBox.warning(
                    None, "Odoo Login Required",
                    f"Stored Odoo credentials failed:\n\n{prefetched['auth_error']}\n\nPlease log in again.")
                if not self.open_settings():
                    return
                config = self.config_service.load_config()
                if not self.config_service.has_valid_odoo_config(config):
                    return
                prefetched = {}
            log.info("start_process: login OK, db=%s user=%s", config.db, config.username)

            # Open the review dialog AFTER the progress dialog has fully closed.
            self._open_review(config, assembly, initial_page, prefetched)
        except Exception as exc:
            self._close_handoff_splash()
            log.exception("start_process crashed: %s", exc)
            # parent=None here too - see the taskbar-visibility note in
            # _read_cad_with_progress().
            QMessageBox.critical(
                None,
                "Unexpected Error",
                f"An unexpected error occurred:\n\n{exc}\n\nSee log: {LOG_PATH}",
            )
        finally:
            self._close_handoff_splash()
            self._busy = False
            log.info("start_process: done")

    def _ensure_logged_in(self) -> AppConfig | None:
        """Load stored creds; prompt the user if missing or the connection
        test fails. Returns a valid AppConfig on success, or None if the
        user cancelled the login dialog.
        """
        config = self.config_service.load_config()
        if not self.config_service.has_valid_odoo_config(config):
            log.info("No stored Odoo config – prompting login")
            if not self.open_settings():
                return None
            config = self.config_service.load_config()
            if not self.config_service.has_valid_odoo_config(config):
                return None
            return config

        log.info("Testing stored Odoo credentials...")
        try:
            self.sync_service.test_connection(config)
            log.info("Stored Odoo credentials OK")
            return config
        except Exception as exc:
            log.warning("Stored Odoo credentials failed: %s", exc)
            # parent=None here too - see the taskbar-visibility note in
            # _read_cad_with_progress().
            QMessageBox.warning(
                None,
                "Odoo Login Required",
                f"Stored Odoo credentials failed:\n\n{exc}\n\nPlease log in again.",
            )
            if not self.open_settings():
                return None
            config = self.config_service.load_config()
            if not self.config_service.has_valid_odoo_config(config):
                return None
            return config

    def _read_cad_with_progress(self, source_mode: str = "active", path: str = "") -> AssemblyDocument | None:
        """Show a progress dialog and read the active Inventor assembly
        on the MAIN thread. This is the only reliable way to talk to
        Inventor COM from a PySide6 app – Inventor binds its COM
        objects to the thread that first created them.

        A live progress bar is driven by a callback passed into the
        resolver. The bar stays in indeterminate ("busy") mode during
        connection / metadata reading, then switches to a percentage bar
        as soon as we know the number of top-level components.
        """
        # NOTE: parent=None (not `self`) is deliberate. `self` is the tray's
        # hidden QMainWindow, and on Windows a dialog "owned" by another
        # window (even a hidden one) never gets its own taskbar button -
        # that's exactly why this dialog used to be impossible to find
        # once something else was on top of it. Giving it no parent makes
        # Windows treat it as an independent top-level window with a real
        # taskbar entry, and it can then be reached via Alt+Tab too.
        # Branded splash-style window (logo, status, 3D model) - same API
        # as ProgressDialog.
        progress = SplashProgress("Reading Inventor document", self.icon, None)
        progress.set_status("Connecting to Inventor...")
        progress.set_progress(0, 0)  # start in indeterminate / busy mode
        # Show the file's own model picture (its saved Inventor preview)
        # instead of a gallery model when possible - see splash_preview.py.
        try:
            live_path, live_kind = path, ""
            if source_mode != "mapped" or not live_path:
                doc = self.active_document()
                if doc and doc.get("supported"):
                    live_path, live_kind = doc.get("path") or "", doc.get("kind") or ""
            if live_path:
                captured = None
                if source_mode != "mapped":
                    # Sharp, high-resolution render of the open document's
                    # view (only once per file version - it's cached).
                    from . import splash_preview

                    if not splash_preview.has_view_capture(live_path):
                        captured = splash_preview.capture_active_view(live_path)
                progress.set_live_model(live_path, live_kind, captured)
        except Exception as exc:
            log.info("Splash live preview skipped: %s", exc)
        # The reader checks for a cancel request between every component
        # at every level of the tree (not just top-level ones), so it's
        # safe to offer Cancel here even though a read can recurse deep
        # into large sub-assemblies - it just stops at the next component
        # boundary rather than mid-COM-call.
        progress.enable_cancel(True)
        progress.set_steps(["Connect to Inventor", "Read assembly", "Scan components"])
        # Own taskbar button (parent=None), so minimizing keeps it
        # reachable there; the read continues in the meantime.
        progress.enable_minimize(True)
        self._active_window = progress
        progress.set_active_step(0)

        app = QApplication.instance()
        # Don't show this immediately - a small assembly can read in well
        # under a second, and popping the dialog up just to close it a
        # moment later makes the window (and its taskbar button) flash on
        # screen. Only reveal it if the read is still running after 250ms.
        progress.show_after_delay(app, delay_ms=250)

        # Repainting the splash (a translucent, layered window) costs
        # 20-50 ms every time. Doing that 2-3 times per component was a
        # big part of a long read, so updates are throttled to ~12/s; the
        # last value always wins and the read itself never waits on it.
        import time as _time
        ui_clock = {"paint": 0.0, "events": 0.0}

        def progress_cb(text: str, current: int = 0, total: int = 0):
            now = _time.monotonic()
            final = bool(total) and current >= total
            if not final and now - ui_clock["paint"] < 0.08:
                return
            ui_clock["paint"] = now
            progress.set_status(text)
            progress.set_progress(current, total)
            if total and total > 0:
                progress.set_active_step(2)
            elif "connect" not in (text or "").lower():
                progress.set_active_step(1)
            # Pump events so the dialog repaints between COM calls.
            app.processEvents()

        # IMPORTANT: progress_cb above is only invoked for TOP-level
        # components (build_tree's own design - see cad_reader.py), so its
        # app.processEvents() call never runs while recursing into a large
        # sub-assembly. cad_reader polls cancel_check between EVERY
        # component at EVERY level, though - so piggybacking a
        # processEvents() call onto cancel_check itself is what actually
        # keeps the Cancel button (and the whole dialog) responsive deep
        # inside a sub-assembly read, not just between top-level items.
        # Without this, clicking Cancel while reading a large nested
        # sub-assembly does nothing until that entire sub-tree finishes,
        # which looks exactly like "Cancel doesn't work" and "the app
        # froze" - because the Qt event loop was never given a chance to
        # process the click at all.
        def cancel_check() -> bool:
            # Keep the window responsive (Cancel / minimize / drag) without
            # pumping the event loop for every single component.
            now = _time.monotonic()
            if now - ui_clock["events"] >= 0.05:
                ui_clock["events"] = now
                app.processEvents()
            return progress.is_cancel_requested()

        log.info("Reading Inventor active assembly (synchronous main-thread call)...")
        assembly: AssemblyDocument | None = None
        error_message: str | None = None
        cancelled = False
        try:
            assembly = self.source_resolver.resolve(
                source_mode, path, progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
            log.info(
                "Inventor assembly read OK: %s (%d top-level children)",
                assembly.filename,
                len(assembly.children),
            )
        except AssemblyReadCancelled:
            cancelled = True
            log.info("Inventor read cancelled by user")
        except Exception as exc:
            error_message = f"{exc}\n\n{traceback.format_exc()}"
            log.exception("Inventor read failed: %s", exc)

        # If it was ever shown, keep it up for at least 400ms total so it
        # doesn't just blink; otherwise this is a no-op (never revealed).
        self._active_window = None
        if assembly is not None and not cancelled and not error_message:
            # Success: keep the splash on screen and hand it over to
            # _open_review, which closes it only once the review window is
            # built and painted - no empty gap, no flicker in between.
            progress.set_status("Preparing the review…")
            progress.set_progress(0, 0)
            app.processEvents()
            self._handoff_splash = progress
            return assembly
        progress.finish(app, min_visible_ms=400)
        # Let Qt actually close the dialog before showing the next window.
        for _ in range(3):
            app.processEvents()

        if cancelled:
            # A deliberate stop, not a failure - no error dialog, just a
            # quiet return to the tray so the user can try again whenever
            # they're ready.
            return None

        if error_message:
            summary, _, details = error_message.partition("\n\n")
            if source_mode == "mapped":
                hint = (f"Could not open and read:\n{os.path.basename(path)}\n\n"
                        "Make sure the file is a valid part or assembly that isn't locked by another program.")
            elif "not running" in summary.lower():
                hint = ("Inventor isn't running, so there is no open document to read.\n\n"
                        "Use \"Open file…\" in the tray menu to pick a part or assembly - the connector "
                        "starts Inventor and opens the file for you.")
            else:
                hint = "Make sure Inventor is running and a part or assembly is the active document."
            box = QMessageBox(QMessageBox.Critical, "Could not read the Inventor document",
                              f"{hint}\n\nReason: {summary}")
            box.setWindowIcon(self.icon)
            box.setDetailedText(error_message)   # traceback behind "Show Details..."
            box.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._bring_to_front(box)
            box.exec()
            return None
        return assembly

    def _close_handoff_splash(self):
        splash = self._handoff_splash
        self._handoff_splash = None
        if splash is not None:
            splash.finish(QApplication.instance(), min_visible_ms=0)

    def _open_review(self, config: AppConfig, assembly: AssemblyDocument, initial_page=None,
                     prefetched=None):
        log.info("Opening review dialog")
        import time as _time
        _t_build = _time.monotonic()
        # parent=None so this gets its own taskbar entry - see the note in
        # _read_cad_with_progress() above.
        dialog = AssemblyReviewDialog(
            config=config,
            assembly=assembly,
            sync_service=self.sync_service,
            selection_service=self.selection_service,
            source_resolver=self.source_resolver,
            icon=self.icon,
            parent=None,
            prefetched=prefetched,
        )
        log.info("Review window built in %.2fs", _time.monotonic() - _t_build)
        dialog.tray_icon = self.tray_icon
        dialog.history = self.history
        if initial_page:
            dialog.open_page(initial_page)
        self._active_window = dialog
        self._show_smoothly(dialog)
        try:
            dialog.exec()
        finally:
            self._active_window = None
        log.info("Review dialog closed")

    def open_settings(self) -> bool:
        config = self.config_service.load_config()
        # parent=None so this gets its own taskbar entry - see the note in
        # _read_cad_with_progress() above.
        dialog = OdooLoginDialog(config, self.config_service, self.sync_service, self.icon, None)
        self._bring_to_front(dialog)
        return dialog.exec() == OdooLoginDialog.Accepted

    def _show_smoothly(self, dialog):
        """Show the (already fully built) review window without flicker.

        No window-opacity fade any more: on Windows, ending an opacity fade
        turns the window from "layered" back to normal, which forces a full
        redraw - that was the flash right after reading. Instead the window
        is sized for the screen, laid out and rendered once off-screen,
        shown fully painted on top of the splash, and the splash closes a
        moment later underneath it.
        """
        import time as _time

        app = QApplication.instance()
        t0 = _time.monotonic()
        splash = self._handoff_splash
        screen = (splash.screen() if splash is not None else None) or QApplication.primaryScreen()
        if screen is not None:
            # Fit the screen BEFORE showing - otherwise Windows shrinks /
            # moves the window right after it appears (a visible jump).
            geo = screen.availableGeometry()
            w = min(dialog.width(), int(geo.width() * 0.94))
            h = min(dialog.height(), int(geo.height() * 0.92))
            dialog.setMinimumSize(min(dialog.minimumWidth(), w), min(dialog.minimumHeight(), h))
            dialog.resize(w, h)
            dialog.move(geo.center().x() - w // 2, geo.center().y() - h // 2)
        dialog.ensurePolished()
        if dialog.layout() is not None:
            dialog.layout().activate()
        try:
            dialog.grab()            # full off-screen render: polish + caches warm
        except Exception:
            pass
        # Modal from the first show (exec() then doesn't re-show it).
        dialog.setWindowModality(Qt.ApplicationModal)
        # "Cloak" the window (Windows DWM) while it is shown and painted the
        # first time - otherwise Windows displays it as a blank white
        # rectangle until the first paint finishes (the white flash).
        cloaked = _set_cloaked(dialog, True)
        if cloaked:
            # Safety net: never leave the window invisible.
            QTimer.singleShot(3000, lambda: _set_cloaked(dialog, False))
        try:
            dialog.show()
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowMinimized)
            dialog.raise_()
            dialog.activateWindow()
            dialog.repaint()             # paint now, not on a later event
            for _ in range(3):
                app.processEvents()
        finally:
            if cloaked:
                _set_cloaked(dialog, False)   # appears fully painted, in one go
        log.info("Review window shown in %.2fs after it was built%s", _time.monotonic() - t0,
                 " (cloaked while painting)" if cloaked else "")
        # Close the splash once the review is on screen above it.
        QTimer.singleShot(150, self._close_handoff_splash)

    @staticmethod
    def _bring_to_front(window):
        """Show a top-level window and make sure it actually lands in
        front of whatever else is on screen, instead of opening behind it.
        """
        window.show()
        window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
        window.raise_()
        window.activateWindow()

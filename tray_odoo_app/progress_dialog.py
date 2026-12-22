from __future__ import annotations

import sys
import time
from typing import Dict, Iterable, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from .theme import C
from .ui_widgets import CHIP_ROLE, LogoBadge, TreeDelegate, button, label, make_icon

# item state -> (chip text, chip kind)
ITEM_STATES = {
    "waiting": ("Waiting", "muted"),
    "working": ("Sending…", "brand"),
    "created": ("Created", "new"),
    "updated": ("Updated", "update"),
    "done": ("Done", "ok"),
    "failed": ("Failed", "error"),
    "skipped": ("Skipped", "warn"),
    "not_sent": ("Not sent", "muted"),
}


def _give_own_taskbar_button(widget) -> None:
    """Windows only: an *owned* window (one with a Qt parent) normally has
    no taskbar button. WS_EX_APPWINDOW gives it one, so it can be
    minimized on its own - like a download window in a download manager -
    while the window that owns it stays where it is."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        GWL_EXSTYLE = -20
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_TOOLWINDOW = 0x00000080
        hwnd = int(widget.winId())
        user32 = ctypes.windll.user32
        get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_ = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        style = get(hwnd, GWL_EXSTYLE)
        set_(hwnd, GWL_EXSTYLE, (style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW)
    except Exception:
        pass


class ProgressDialog(QDialog):
    """Progress window with a live bar, status text and optional extras.

    * Indeterminate (default) - animated busy bar while the caller does
      something that cannot be measured (e.g. the initial CAD read).
    * Determinate - ``set_progress(current, total)``.
    * ``set_steps()`` - phase checklist under the bar.
    * ``set_items()`` / ``set_item_state()`` - an expandable "details"
      list with one row per item (like the connections list in a download
      manager), updated live.
    * ``enable_cancel()`` - for work that can be stopped *between* steps.
    * ``enable_minimize()`` - a Minimize button. The window has its own
      taskbar button (title = live percentage); minimizing it hides only
      this window, the owner stays open and the work keeps running.
    * ``set_modeless()`` - don't block the owner window while running.
    """

    def __init__(self, title: str, icon, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(icon)
        self.setModal(True)
        # Real top-level window even when owned, so it gets its own
        # title bar buttons and (see _give_own_taskbar_button) taskbar entry.
        self.setWindowFlags(Qt.Window | Qt.WindowTitleHint | Qt.CustomizeWindowHint)
        self.setFixedWidth(600)
        self.setStyleSheet(f"QDialog {{ background: {C.CARD}; }}")

        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QVBoxLayout.SetFixedSize)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(LogoBadge(40), 0, Qt.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_label = label(title, "h3")
        self.title_label.setStyleSheet("font-size: 12pt; font-weight: 700;")
        titles.addWidget(self.title_label)
        self.status_label = label("Please wait...", "muted", wrap=True)
        self.status_label.setMinimumHeight(20)
        self.status_label.setFixedWidth(430)
        titles.addWidget(self.status_label)
        head.addLayout(titles, 1)
        layout.addLayout(head)
        layout.addSpacing(6)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # start indeterminate
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)

        meta = QHBoxLayout()
        self.step_label = label("", "small")
        meta.addWidget(self.step_label)
        meta.addStretch(1)
        self.elapsed_label = label("", "small")
        meta.addWidget(self.elapsed_label)
        meta.addSpacing(12)
        self.percent_label = label("", "small")
        self.percent_label.setStyleSheet(f"color: {C.INK_2}; font-weight: 600; font-size: 9pt;")
        meta.addWidget(self.percent_label)
        layout.addLayout(meta)

        # Optional checklist of phases - see set_steps().
        self._steps_box = QVBoxLayout()
        self._steps_box.setSpacing(7)
        self._step_rows = []
        self._active_step = -1
        layout.addLayout(self._steps_box)

        # Optional details list - see set_items().
        self.details = QTreeWidget()
        self.details.setColumnCount(4)
        self.details.setHeaderLabels(["#", "PART NO", "NAME", "STATUS"])
        self.details.setRootIsDecorated(False)
        self.details.setItemDelegate(TreeDelegate(self.details))
        self.details.setSelectionMode(QAbstractItemView.NoSelection)
        self.details.setFocusPolicy(Qt.NoFocus)
        self.details.setUniformRowHeights(True)
        self.details.setFixedHeight(230)
        hdr = self.details.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        for col, w in ((0, 40), (1, 130), (3, 110)):
            hdr.setSectionResizeMode(col, QHeaderView.Fixed)
            self.details.setColumnWidth(col, w)
        self.details.setVisible(False)
        self.details_summary = label("", "small")
        self.details_summary.setVisible(False)
        layout.addWidget(self.details)
        layout.addWidget(self.details_summary)
        self._items: Dict[str, QTreeWidgetItem] = {}
        self._item_states: Dict[str, str] = {}

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.details_button = button("Show details", variant="ghost")
        self.details_button.setVisible(False)
        self.details_button.clicked.connect(lambda: self.toggle_details())
        button_row.addWidget(self.details_button)
        self.background_hint = label("", "small")
        button_row.addWidget(self.background_hint)
        button_row.addStretch(1)
        self.minimize_button = button("Minimize", icon=make_icon("minimize", C.INK_2))
        self.minimize_button.setToolTip("Minimize this window only - the work keeps running. "
                                        "Click its taskbar button to bring it back.")
        self.minimize_button.setVisible(False)
        self.minimize_button.clicked.connect(self.minimize_to_taskbar)
        button_row.addWidget(self.minimize_button)
        # Hidden unless enable_cancel() is called - most uses of this
        # dialog (e.g. the Inventor read) can't be safely stopped
        # partway through, so no button is shown for those by default.
        self.cancel_button = button("Cancel")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        button_row.addWidget(self.cancel_button)
        layout.addSpacing(4)
        layout.addLayout(button_row)

        self._allow_close = False
        self._base_title = title
        self._percent: Optional[int] = None
        self._shown_at = None
        self._started_at = time.monotonic()
        self._reveal_timer = None
        self._cancel_requested = False
        self._taskbar_fixed = False

    # ------------------------------------------------------------------
    # Flicker-free show/close - call from the main thread only.
    #
    # Work is sometimes near-instant (a small assembly, a fast server).
    # Showing this dialog immediately and closing it a moment later makes
    # it flash on screen - and its taskbar button blink. The dialog is
    # only revealed if the work is still running after a short delay, and
    # once revealed it's kept up for a minimum time so it never just blinks.
    # ------------------------------------------------------------------

    def show_after_delay(self, app, delay_ms: int = 250):
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.timeout.connect(self._reveal)
        self._reveal_timer.start(delay_ms)

    def _reveal(self):
        if self._shown_at is not None or getattr(self, "_docked", False):
            return
        if not self._taskbar_fixed and getattr(self, "_own_taskbar", True):
            _give_own_taskbar_button(self)
            self._taskbar_fixed = True
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self._shown_at = time.monotonic()

    def finish(self, app, min_visible_ms: int = 400):
        """Call when the work this dialog was tracking has finished.

        Cancels the pending reveal if it never fired, or - if it was
        shown - waits out any remaining time under `min_visible_ms`
        before closing so it doesn't just blink.
        """
        if self._reveal_timer is not None:
            self._reveal_timer.stop()
        if self._shown_at is not None and not self.is_minimized() and not self.is_docked():
            elapsed_ms = (time.monotonic() - self._shown_at) * 1000
            remaining = (min_visible_ms - elapsed_ms) / 1000
            if remaining > 0:
                end = time.monotonic() + remaining
                while time.monotonic() < end:
                    app.processEvents()
        self.close_now()

    def was_shown(self) -> bool:
        return self._shown_at is not None

    # ------------------------------------------------------------------
    # Public API - call from the main thread only.
    # ------------------------------------------------------------------

    def set_status(self, text: str):
        self.status_label.setText(text)
        self._tick_elapsed()

    def set_title(self, text: str):
        self._base_title = text
        self.title_label.setText(text)
        self._update_window_title()

    def set_progress(self, current: int, total: int):
        """Switch to a determinate progress bar and update its value.

        Pass total=0 (or negative) to go back to indeterminate mode.
        """
        if total is None or total <= 0:
            self.progress.setRange(0, 0)
            self.step_label.setText("")
            self.percent_label.setText("")
            self._percent = None
            self._update_window_title()
            return

        current = max(0, min(current, total))
        if self.progress.maximum() != total:
            self.progress.setRange(0, total)
        self.progress.setValue(current)
        percent = int(round(100.0 * current / total)) if total else 0
        self.percent_label.setText(f"{percent}%")
        self.step_label.setText(f"{current} of {total}")
        if percent != self._percent:
            self._percent = percent
            self._update_window_title()

    def percent(self) -> Optional[int]:
        """Last shown percentage, or None while indeterminate."""
        return self._percent

    def _tick_elapsed(self):
        secs = int(time.monotonic() - self._started_at)
        self.elapsed_label.setText(f"Elapsed {secs // 60}:{secs % 60:02d}")

    def _update_window_title(self):
        prefix = f"{self._percent}% · " if self._percent is not None else ""
        self.setWindowTitle(prefix + self._base_title)

    # ------------------------------------------------------------------
    # Minimize (only this window) / modeless
    # ------------------------------------------------------------------

    def enable_minimize(self, enabled: bool = True):
        self.minimize_button.setVisible(enabled)
        flags = Qt.Window | Qt.WindowTitleHint | Qt.CustomizeWindowHint
        if enabled:
            flags |= Qt.WindowMinimizeButtonHint
        visible = self.isVisible()
        self.setWindowFlags(flags)
        if visible:
            self.show()

    def set_modeless(self, modeless: bool = True):
        """Let the owner window stay usable while this runs (the caller
        is responsible for locking whatever must not change)."""
        self.setModal(not modeless)
        self.setWindowModality(Qt.NonModal if modeless else Qt.ApplicationModal)

    def set_minimize_handler(self, handler, target_rect=None):
        """Minimize INTO the owner window instead of the Windows taskbar:
        the Minimize button hides this window and calls ``handler`` (which
        shows a compact progress strip in the owner). ``restore()`` brings
        the window back. No taskbar button of its own in this mode."""
        self._minimize_handler = handler
        self._minimize_target = target_rect   # () -> QRect (global) the window shrinks into
        self._own_taskbar = False
        # our own Minimize button only - the title-bar one would go to the taskbar
        flags = Qt.Window | Qt.WindowTitleHint | Qt.CustomizeWindowHint
        visible = self.isVisible()
        self.setWindowFlags(flags)
        self.minimize_button.setVisible(True)
        self.minimize_button.setToolTip("Minimize into the review window - the push keeps running. "
                                        "Click the progress strip there to open it again.")
        if visible:
            self.show()

    def minimize_to_taskbar(self):
        handler = getattr(self, "_minimize_handler", None)
        if handler is not None:
            self._docked = True
            handler()                       # show the strip first, so it has a position
            QApplication.processEvents()
            target = self._minimize_target() if self._minimize_target else None
            self._animate_to(target, hide_after=True)
            return
        self.showMinimized()

    # ---- shrink / grow animation between this window and the strip ----
    def _animate_to(self, target, hide_after: bool):
        from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPropertyAnimation, QRect

        running = getattr(self, "_anim_group", None)
        if running is not None:
            running.stop()
            self.setWindowOpacity(1.0)
        if hide_after or not hasattr(self, "_normal_geometry"):
            self._normal_geometry = self.geometry() if hide_after else self.geometry()
        if target is None or not isinstance(target, QRect) or target.isEmpty():
            if hide_after:
                self.hide()
            return
        # Slide (keeping the window's size) towards the strip while fading.
        # Shrinking the window itself made Windows refuse every frame (the
        # layout has a minimum height) and print "QWindowsWindow::setGeometry:
        # Unable to set geometry" warnings in the terminal.
        normal = self._normal_geometry
        near = QRect(normal)
        near.moveCenter(target.center())
        start, end = (self.geometry(), near) if hide_after else (near, normal)
        group = QParallelAnimationGroup(self)
        geo = QPropertyAnimation(self, b"geometry", group)
        geo.setDuration(240)
        geo.setStartValue(start)
        geo.setEndValue(end)
        geo.setEasingCurve(QEasingCurve.InOutCubic)
        fade = QPropertyAnimation(self, b"windowOpacity", group)
        fade.setDuration(240)
        fade.setStartValue(1.0 if hide_after else 0.25)
        fade.setEndValue(0.25 if hide_after else 1.0)
        group.addAnimation(geo)
        group.addAnimation(fade)

        def done():
            if hide_after:
                self.hide()
            self.setWindowOpacity(1.0)
            self.setGeometry(self._normal_geometry)

        group.finished.connect(done)
        if not hide_after:
            self.setGeometry(start)
            self.setWindowOpacity(0.25)
            self.show()
            self.raise_()
            self.activateWindow()
        self._anim_group = group
        group.start()

    def is_docked(self) -> bool:
        return bool(getattr(self, "_docked", False))

    def is_minimized(self) -> bool:
        return bool(self.windowState() & Qt.WindowMinimized)

    def restore(self):
        if getattr(self, "_docked", False) and not self._allow_close:
            self._docked = False
            target = self._minimize_target() if getattr(self, "_minimize_target", None) else None
            if target is not None and hasattr(self, "_normal_geometry"):
                self._animate_to(target, hide_after=False)   # grow back out of the strip
            else:
                self.show()
                self.raise_()
                self.activateWindow()
            return
        if not self.isVisible():
            return
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------
    # Optional phase checklist
    # ------------------------------------------------------------------

    def set_steps(self, names):
        """Show a checklist of phases under the bar. Advance it with
        ``set_active_step(i)``; ``mark_all_done()`` ticks everything."""
        for icon_lbl, text_lbl in self._step_rows:
            icon_lbl.deleteLater()
            text_lbl.deleteLater()
        self._step_rows = []
        for name in names:
            row = QHBoxLayout()
            row.setSpacing(10)
            icon_lbl = QLabel()
            icon_lbl.setFixedSize(16, 16)
            text_lbl = label(name)
            row.addWidget(icon_lbl)
            row.addWidget(text_lbl, 1)
            self._steps_box.addLayout(row)
            self._step_rows.append((icon_lbl, text_lbl))
        self._active_step = -1
        self._paint_steps()

    def set_active_step(self, index: int):
        if index == self._active_step or not self._step_rows:
            return
        self._active_step = max(self._active_step, index)
        self._paint_steps()

    def mark_all_done(self):
        self._active_step = len(self._step_rows)
        self._paint_steps()

    def _paint_steps(self):
        done_icon = make_icon("check", C.GREEN, 16).pixmap(16, 16)
        for i, (icon_lbl, text_lbl) in enumerate(self._step_rows):
            if i < self._active_step:
                icon_lbl.setStyleSheet("")
                icon_lbl.setPixmap(done_icon)
                text_lbl.setStyleSheet(f"color: {C.INK_2};")
            elif i == self._active_step:
                icon_lbl.setStyleSheet("")
                icon_lbl.setPixmap(make_icon("arrow-right", C.BRAND, 16).pixmap(16, 16))
                text_lbl.setStyleSheet(f"color: {C.INK}; font-weight: 700;")
            else:
                icon_lbl.clear()
                icon_lbl.setStyleSheet(
                    f"border: 1.5px solid {C.LINE}; border-radius: 8px; background: transparent;"
                )
                text_lbl.setStyleSheet(f"color: {C.MUTED};")

    # ------------------------------------------------------------------
    # Optional details list
    # ------------------------------------------------------------------

    def set_items(self, items: Iterable[Tuple[str, str, str]], show: bool = False):
        """``items``: (key, part number, name). All start as "Waiting"."""
        self.details.clear()
        self._items.clear()
        self._item_states.clear()
        for n, (key, part, name) in enumerate(items, start=1):
            it = QTreeWidgetItem([str(n), part, name, ""])
            it.setToolTip(2, name)
            it.setForeground(0, Qt.gray)
            self.details.addTopLevelItem(it)
            self._items[key] = it
            self._set_state(key, "waiting")
        self.details_button.setVisible(bool(self._items))
        self._update_details_summary()
        if show:
            self.toggle_details(force=True)

    def set_item_state(self, key: str, state: str, note: str = ""):
        if key not in self._items:
            return
        self._set_state(key, state, note)
        self._update_details_summary()
        if state == "working" and self.details.isVisible():
            self.details.scrollToItem(self._items[key])

    def item_state(self, key: str) -> Optional[str]:
        return self._item_states.get(key)

    def mark_remaining(self, state: str = "not_sent"):
        for key, st in list(self._item_states.items()):
            if st in ("waiting", "working"):
                self._set_state(key, state)
        self._update_details_summary()

    def _set_state(self, key: str, state: str, note: str = ""):
        it = self._items[key]
        self._item_states[key] = state
        it.setData(3, CHIP_ROLE, ITEM_STATES.get(state, ITEM_STATES["waiting"]))
        it.setToolTip(3, note)
        f = it.font(1)
        f.setBold(state == "working")
        it.setFont(1, f)

    def _update_details_summary(self):
        states = list(self._item_states.values())
        done = sum(1 for s in states if s in ("created", "updated", "done"))
        failed = sum(1 for s in states if s == "failed")
        skipped = sum(1 for s in states if s in ("skipped", "not_sent"))
        parts = [f"{done} of {len(states)} done"]
        if failed:
            parts.append(f"{failed} failed")
        if skipped:
            parts.append(f"{skipped} not sent")
        self.details_summary.setText(" · ".join(parts))

    def toggle_details(self, force: Optional[bool] = None):
        show = (not self.details.isVisible()) if force is None else bool(force)
        self.details.setVisible(show)
        self.details_summary.setVisible(show)
        self.details_button.setText("Hide details" if show else "Show details")

    # ------------------------------------------------------------------
    # Cancel support - opt-in, see enable_cancel().
    # ------------------------------------------------------------------

    def enable_cancel(self, enabled: bool = True):
        """Show the Cancel button for work that can be safely stopped
        between steps. The caller polls ``is_cancel_requested()``."""
        self.cancel_button.setVisible(enabled)

    def is_cancel_requested(self) -> bool:
        return self._cancel_requested

    def _on_cancel_clicked(self):
        if self._cancel_requested:
            return
        self._cancel_requested = True
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling...")
        self.set_status("Cancelling - finishing the current item, then stopping...")

    # ------------------------------------------------------------------
    # Close guards
    # ------------------------------------------------------------------

    def reject(self):
        # Esc/Alt-F4: if Cancel is available, treat it the same as
        # clicking Cancel. Otherwise ignore it - this dialog can't be
        # closed by the user while work is in progress.
        if self._allow_close:
            super().reject()
        elif self.cancel_button.isVisible():
            self._on_cancel_clicked()

    def allow_close(self):
        self._allow_close = True

    def close_now(self):
        running = getattr(self, "_anim_group", None)
        if running is not None:
            running.stop()
        self._allow_close = True
        self.accept()

"""Tray UI: left-click flyout panel, right-click menu, About dialog.

Everything talks to the app through a small controller object (the
TrayApplication) that provides:

  data    : status_info() -> dict(db, host, user, configured)
            active_document() -> dict(title, path) | None
            history.load() / history.recent_assemblies() / history.last()
            push_state() -> dict(title, status, percent) | None
            is_busy() -> bool
  actions : process_active(), open_assembly_file(path=""), open_field_mapping(),
            open_settings(), open_log_folder(), show_about(), quit_app(),
            show_running(), cancel_push(), set_autostart(bool)
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from . import autostart
from .history_service import describe, when
from .splash import APP_NAME, APP_VERSION
from .theme import C
from .thumbnails import ThumbnailLoader
from .ui_widgets import Chip, LogoBadge, LogoWidget, PartThumb, StatusDot, button, label, make_icon

PANEL_W = 384


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


class _FooterButton(QToolButton):
    def __init__(self, icon_kind: str, text: str, on_click):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setIcon(make_icon(icon_kind, C.BRAND, 18))
        self.setIconSize(QSize(18, 18))
        self.setText(text)
        self.setMinimumHeight(60)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet(
            "QToolButton { background: transparent; border: none; padding: 8px 0 6px 0;"
            f" font-size: 8.5pt; font-weight: 600; color: {C.INK_2}; }}"
            "QToolButton:hover { background: #F2F3F8; }"
        )
        self.clicked.connect(on_click)


class TrayPanel(QWidget):
    """Frameless flyout shown above the tray icon on left-click."""

    def __init__(self, ctrl, parent=None):
        super().__init__(parent)
        self.ctrl = ctrl
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.card = QFrame()
        self.card.setObjectName("PanelCard")
        self.card.setStyleSheet(f"QFrame#PanelCard {{ background: {C.CARD}; border-radius: 14px; }}")
        self.card.setFixedWidth(PANEL_W)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(10, 20, 50, 110))
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(0)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._push_widgets = None

    # ------------------------------------------------------------------
    def popup_near(self, anchor: Optional[QRect]):
        self.rebuild()
        self.adjustSize()
        screen = QGuiApplication.screenAt(anchor.center() if anchor and anchor.isValid() else QCursor.pos()) \
            or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        w, h = self.sizeHint().width(), self.sizeHint().height()
        if anchor is not None and anchor.isValid():
            x = anchor.center().x() - w // 2
            y = anchor.top() - h if anchor.top() - h >= avail.top() else anchor.bottom()
        else:
            x, y = avail.right() - w, avail.bottom() - h
        x = max(avail.left(), min(x, avail.right() - w))
        y = max(avail.top(), min(y, avail.bottom() - h))
        self.move(QPoint(x, y))
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start(500)

    def hideEvent(self, event):  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _run(self, fn):
        def go():
            self.hide()
            QTimer.singleShot(0, fn)
        return go

    # ------------------------------------------------------------------
    def rebuild(self):
        _clear(self.body)
        self._push_widgets = None
        info = self.ctrl.status_info()
        push = self.ctrl.push_state()

        # header
        head = QFrame()
        head.setObjectName("PanelHead")
        head.setStyleSheet(
            "QFrame#PanelHead { border-top-left-radius: 14px; border-top-right-radius: 14px;"
            " background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2A3C93, stop:1 %s); }" % C.BRAND
        )
        h = QVBoxLayout(head)
        h.setContentsMargins(18, 16, 18, 16)
        h.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(LogoWidget(26, on_dark=True))
        top.addStretch(1)
        pill = QFrame()
        pill.setObjectName("Pill")
        pill.setStyleSheet("QFrame#Pill { background: rgba(255,255,255,0.14); border-radius: 11px; }")
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(9, 3, 10, 3)
        pl.setSpacing(6)
        pl.addWidget(StatusDot("#2DB35E" if info.get("configured") else C.RED))
        pt = label(info.get("db") or "Not connected")
        pt.setStyleSheet("color: #FFFFFF; font-size: 8.5pt;")
        pl.addWidget(pt)
        top.addWidget(pill)
        h.addLayout(top)
        h.addSpacing(8)
        if push:
            title = label(push["title"])
            sub = label(push.get("status") or "", wrap=True)
        else:
            title = label(APP_NAME)
            sub = label(info.get("user") or "Configure the Odoo connection to start")
        title.setStyleSheet("color: #FFFFFF; font-size: 12pt; font-weight: 700;")
        sub.setStyleSheet("color: rgba(255,255,255,0.75); font-size: 8.5pt;")
        h.addWidget(title)
        h.addWidget(sub)
        self.body.addWidget(head)

        content = QVBoxLayout()
        content.setContentsMargins(16, 14, 16, 4)
        content.setSpacing(8)
        self.body.addLayout(content)

        if push:
            bar = QProgressBar()
            bar.setTextVisible(False)
            if push.get("percent") is None:
                bar.setRange(0, 0)
            else:
                bar.setRange(0, 100)
                bar.setValue(push["percent"])
            content.addWidget(bar)
            content.addSpacing(4)
            content.addWidget(button("Show push window", variant="primary", size="lg",
                                     on_click=self._run(self.ctrl.show_running)))
            content.addWidget(button("Cancel push", on_click=self._run(self.ctrl.cancel_push)))
            self._push_widgets = (title, sub, bar)
        elif self.ctrl.is_busy():
            content.addWidget(label("A connector window is open.", "muted"))
            content.addWidget(button("Show it", variant="primary", size="lg",
                                     on_click=self._run(self.ctrl.show_running)))
        else:
            doc = self.ctrl.active_document()
            card = QFrame()
            card.setProperty("card", True)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(12)
            thumb = PartThumb(height=48)
            thumb.setFixedWidth(58)
            cl.addWidget(thumb)
            col = QVBoxLayout()
            col.setSpacing(1)
            if doc:
                thumb.set_kind(doc.get("is_assembly", True),
                               {"assembly": ".iam", "part": ".ipt"}.get(doc.get("kind"), ""))
                ThumbnailLoader.instance().request(doc.get("path", ""), lambda _p, pm: thumb.set_pixmap(pm))
                name = label(doc["title"])
                name.setStyleSheet("font-weight: 700; font-size: 10.5pt;")
                col.addWidget(name)
                kind_text = {"assembly": "Assembly", "part": "Part", "drawing": "Drawing - not supported"}.get(
                    doc.get("kind"), "Not supported")
                col.addWidget(label(f"{kind_text} · open in Inventor", "small"))
            else:
                thumb.set_kind(True, "")
                name = label("No part or assembly open")
                name.setStyleSheet("font-weight: 700; font-size: 10.5pt;")
                col.addWidget(name)
                col.addWidget(label("Open one in Inventor, or pick a file below.", "small", wrap=True))
            cl.addLayout(col, 1)
            content.addWidget(card)
            what = "part" if doc and doc.get("kind") == "part" else "assembly"
            primary = button(f"Process active {what}", variant="primary", size="lg",
                             icon=make_icon("play", "#FFFFFF"), on_click=self._run(self.ctrl.process_active))
            primary.setEnabled(bool(doc) and doc.get("supported", True))
            content.addWidget(primary)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(button("Open file…", icon=make_icon("folder", C.INK_2),
                                 on_click=self._run(lambda: self.ctrl.open_assembly_file(""))), 1)
            row.addWidget(button("Field mapping", icon=make_icon("list", C.INK_2),
                                 on_click=self._run(self.ctrl.open_field_mapping)), 1)
            content.addLayout(row)

        # recent
        entries = self.ctrl.history.load()[:3]
        if entries:
            content.addSpacing(6)
            content.addWidget(label("RECENT", "section"))
            for e in entries:
                content.addWidget(self._recent_row(e))
        else:
            content.addSpacing(4)
            content.addWidget(label("Your pushes will appear here.", "small"))
        content.addSpacing(8)

        # footer
        foot = QFrame()
        foot.setObjectName("PanelFoot")
        foot.setStyleSheet(f"QFrame#PanelFoot {{ border-top: 1px solid {C.LINE}; border-bottom-left-radius: 14px; border-bottom-right-radius: 14px; }}")
        foot.setMinimumHeight(61)
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(0)
        for kind, text, fn in (("plug", "Connection", self.ctrl.open_settings),
                               ("file", "Logs", self.ctrl.open_log_folder),
                               ("info", "About", self.ctrl.show_about),
                               ("power", "Exit", self.ctrl.quit_app)):
            fl.addWidget(_FooterButton(kind, text, self._run(fn)), 1)
        self.body.addWidget(foot)

    def _recent_row(self, entry: dict) -> QWidget:
        w = QPushButton()
        w.setFlat(True)
        w.setCursor(Qt.PointingHandCursor)
        w.setFixedHeight(40)
        w.setToolTip(f"{entry.get('path', '')}\n{describe(entry)[2]}\nClick to process this file again")
        w.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-bottom: 1px solid %s;"
            " border-radius: 0; text-align: left; }"
            "QPushButton:hover { background: #F6F7FB; }" % C.LINE_SOFT
        )
        lay = QHBoxLayout(w)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(8)
        name = label(entry.get("part_number") or entry.get("filename") or "?")
        name.setStyleSheet("font-weight: 600;")
        lay.addWidget(name)
        lay.addStretch(1)
        lay.addWidget(label(when(entry), "small"))
        text, kind, _summary = describe(entry)
        lay.addWidget(Chip(text, kind))
        for child in w.findChildren(QWidget):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
        path = entry.get("path") or ""
        if path and not self.ctrl.is_busy():
            w.clicked.connect(self._run(lambda: self.ctrl.open_assembly_file(path)))
        return w

    def _tick(self):
        push = self.ctrl.push_state()
        if self._push_widgets is None:
            if push:
                self.rebuild()
            return
        if push is None:
            self.rebuild()
            return
        title, sub, bar = self._push_widgets
        title.setText(push["title"])
        sub.setText(push.get("status") or "")
        if push.get("percent") is not None:
            bar.setRange(0, 100)
            bar.setValue(push["percent"])


# ── Right-click menu ────────────────────────────────────────────────────
class _HeaderRow(QWidget):
    def __init__(self, info: dict):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 18, 10)
        lay.setSpacing(10)
        lay.addWidget(LogoBadge(32))
        col = QVBoxLayout()
        col.setSpacing(1)
        t = label(f"{APP_NAME} {APP_VERSION}")
        t.setStyleSheet("font-weight: 700;")
        col.addWidget(t)
        st = QHBoxLayout()
        st.setSpacing(6)
        st.addWidget(StatusDot("#2DB35E" if info.get("configured") else C.RED))
        st.addWidget(label(f"{info.get('db')} · {info.get('host')}" if info.get("configured")
                           else "Odoo not configured", "small"))
        st.addStretch(1)
        col.addLayout(st)
        lay.addLayout(col, 1)


class _PrimaryRow(QWidget):
    def __init__(self, title: str, subtitle: str, enabled: bool, on_click):
        super().__init__()
        self._enabled = enabled
        self._on_click = on_click
        self.setObjectName("PrimaryRow")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 18, 8)
        lay.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(make_icon("play", C.BRAND if enabled else C.MUTED, 14).pixmap(14, 14))
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = label(title)
        t.setStyleSheet(f"font-weight: 700; color: {C.INK if enabled else C.MUTED};")
        col.addWidget(t)
        col.addWidget(label(subtitle, "small"))
        lay.addLayout(col, 1)
        self._paint(False)

    def _paint(self, hover: bool):
        bg = C.BRAND_SOFT if (hover and self._enabled) else "#F5F6FB"
        self.setStyleSheet(f"QWidget#PrimaryRow {{ background: {bg}; border-radius: 6px; margin: 2px 4px; }}")

    def enterEvent(self, e):  # noqa: N802
        self._paint(True)

    def leaveEvent(self, e):  # noqa: N802
        self._paint(False)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._enabled and e.button() == Qt.LeftButton:
            menu = self.parent()
            while menu is not None and not isinstance(menu, QMenu):
                menu = menu.parent()
            if menu is not None:
                menu.close()
            QTimer.singleShot(0, self._on_click)


def _section(menu: QMenu, text: str):
    act = QWidgetAction(menu)
    lbl = label(text, "section")
    lbl.setContentsMargins(14, 6, 10, 2)
    act.setDefaultWidget(lbl)
    act.setEnabled(False)
    menu.addAction(act)


def populate_context_menu(menu: QMenu, ctrl) -> None:
    """(Re)build the right-click menu - called on every aboutToShow."""
    menu.clear()
    info = ctrl.status_info()
    push = ctrl.push_state()
    busy = ctrl.is_busy()

    head = QWidgetAction(menu)
    head.setDefaultWidget(_HeaderRow(info))
    head.setEnabled(False)
    menu.addAction(head)
    menu.addSeparator()

    if push:
        row = QWidgetAction(menu)
        pct = f" · {push['percent']}%" if push.get("percent") is not None else ""
        row.setDefaultWidget(_PrimaryRow("Show push window", f"{push['title']}{pct}", True, ctrl.show_running))
        menu.addAction(row)
        menu.addAction(make_icon("close", C.INK_2), "Cancel push", ctrl.cancel_push)
    elif busy:
        row = QWidgetAction(menu)
        row.setDefaultWidget(_PrimaryRow("Show connector window", "A review is open", True, ctrl.show_running))
        menu.addAction(row)
    else:
        doc = ctrl.active_document()
        ok = bool(doc) and doc.get("supported", True)
        sub = doc["title"] if doc else "No part or assembly open in Inventor"
        if doc and not ok:
            sub += " (drawings are not supported)"
        what = "part" if doc and doc.get("kind") == "part" else "assembly"
        row = QWidgetAction(menu)
        row.setDefaultWidget(_PrimaryRow(f"Process active {what}", sub, ok, ctrl.process_active))
        menu.addAction(row)
        menu.addAction(make_icon("folder", C.INK_2), "Open part or assembly file…", lambda: ctrl.open_assembly_file(""))
        recent = ctrl.history.recent_assemblies()
        sub_menu = menu.addMenu(make_icon("clock", C.INK_2), "Recent files")
        if recent:
            for e in recent:
                path = e.get("path", "")
                act = sub_menu.addAction(f"{e.get('filename') or e.get('part_number')}    {when(e)}")
                act.setToolTip(path)
                act.triggered.connect(lambda _=False, p=path: ctrl.open_assembly_file(p))
        else:
            none = sub_menu.addAction("No recent files")
            none.setEnabled(False)

    last = ctrl.history.last()
    if last:
        menu.addSeparator()
        _section(menu, "LAST PUSH")
        text, kind, summary = describe(last)
        icon = make_icon("check", C.GREEN) if kind == "ok" else make_icon("warning", C.AMBER if kind != "error" else C.RED)
        act = menu.addAction(icon, f"{last.get('part_number')} · {summary}    {when(last)} · {text}")
        act.setToolTip(last.get("error") or last.get("path", ""))
        act.triggered.connect(lambda: ctrl.show_last_push(last))

    menu.addSeparator()
    _section(menu, "SETTINGS")
    conn = menu.addAction(make_icon("plug", C.INK_2), "Odoo connection…", ctrl.open_settings)
    conn.setEnabled(not busy)
    fm = menu.addAction(make_icon("list", C.INK_2), "Field mapping…", ctrl.open_field_mapping)
    fm.setEnabled(not busy)
    if autostart.supported():
        auto = menu.addAction("Start with Windows")
        auto.setCheckable(True)
        auto.setChecked(autostart.is_enabled())
        auto.toggled.connect(ctrl.set_autostart)
    vendor = menu.addAction("Create missing vendors automatically")
    vendor.setCheckable(True)
    vendor.setChecked(ctrl.vendor_auto_create())
    vendor.setToolTip("When a part's vendor doesn't exist in Odoo, create it (as a supplier company) "
                      "during push instead of skipping its vendor line.")
    vendor.setEnabled(not busy)
    vendor.toggled.connect(ctrl.set_vendor_auto_create)
    material = menu.addAction("Create missing raw materials automatically")
    material.setCheckable(True)
    material.setChecked(ctrl.material_auto_create())
    material.setToolTip("When a part's raw material (Bill of Materials › Component) doesn't exist in Odoo, "
                        "create it as a storable, purchasable product during push instead of skipping "
                        "its BoM line.")
    material.setEnabled(not busy)
    material.toggled.connect(ctrl.set_material_auto_create)
    workcenter = menu.addAction("Create missing work centers automatically")
    workcenter.setCheckable(True)
    workcenter.setChecked(ctrl.workcenter_auto_create())
    workcenter.setToolTip("When a BoM operation's work center (BoM Operation › Work center) doesn't exist in "
                          "Odoo, create it during push instead of skipping the operation.")
    workcenter.setEnabled(not busy)
    workcenter.toggled.connect(ctrl.set_workcenter_auto_create)
    menu.setToolTipsVisible(True)

    menu.addSeparator()
    menu.addAction(make_icon("file", C.INK_2), "Open log folder", ctrl.open_log_folder)
    menu.addAction(make_icon("info", C.INK_2), "About", ctrl.show_about)
    menu.addAction(make_icon("power", C.INK_2), "Exit", ctrl.quit_app)


# ── About ───────────────────────────────────────────────────────────────
class AboutDialog(QDialog):
    def __init__(self, icon, log_path: str, config_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setWindowIcon(icon)
        self.setStyleSheet(f"QDialog {{ background: {C.CARD}; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 24, 26, 20)
        lay.setSpacing(8)
        lay.addWidget(LogoBadge(46))
        lay.addSpacing(6)
        lay.addWidget(label(APP_NAME, "h2"))
        lay.addWidget(label(f"Version {APP_VERSION}", "muted"))
        lay.addWidget(label("Pushes Inventor assemblies to Odoo as products, Bills of Materials "
                            "and CAD attachments.", wrap=True))
        lay.addSpacing(6)
        lay.addWidget(label("Log file", "section"))
        lay.addWidget(label(log_path, "small", wrap=True, selectable=True))
        lay.addWidget(label("Settings folder", "section"))
        lay.addWidget(label(config_dir, "small", wrap=True, selectable=True))
        lay.addSpacing(8)
        lay.addWidget(label("© Aktiv Software", "small"))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Close", variant="primary", on_click=self.accept))
        lay.addLayout(row)
        self.setFixedWidth(420)

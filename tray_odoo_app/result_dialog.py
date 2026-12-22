"""Styled push-result dialog (success / partial / cancelled / failed)."""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .models import OdooPushResult
from .theme import C
from .ui_widgets import button, label, make_icon


class _ResultBadge(QWidget):
    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(44, 44)

    def paintEvent(self, event):  # noqa: N802
        colors = {"ok": (C.GREEN, C.GREEN_SOFT), "partial": (C.AMBER, C.AMBER_SOFT),
                  "warn": (C.AMBER, C.AMBER_SOFT),
                  "cancelled": (C.SLATE, C.SLATE_SOFT), "failed": (C.RED, C.RED_SOFT)}
        fg, bg = colors.get(self.kind, colors["ok"])
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(bg))
        p.drawEllipse(QRectF(0, 0, 44, 44))
        p.setPen(QPen(QColor(fg), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.kind == "ok":
            path = QPainterPath(QPointF(13, 23)); path.lineTo(QPointF(19.5, 29)); path.lineTo(QPointF(31, 16))
            p.drawPath(path)
        elif self.kind in ("partial", "failed", "warn"):
            p.drawLine(QPointF(22, 13), QPointF(22, 25))
            p.drawPoint(QPointF(22, 31))
        else:
            p.drawLine(QPointF(15, 22), QPointF(29, 22))
        p.end()


def _tile(value, caption: str, fg: str, bg: str) -> QWidget:
    w = QWidget()
    w.setObjectName("Tile")
    w.setStyleSheet(f"QWidget#Tile {{ background: {bg}; border-radius: 8px; }}")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(0)
    v = label(str(value))
    v.setStyleSheet(f"color: {fg}; font-size: 17pt; font-weight: 700;")
    lay.addWidget(v)
    lay.addWidget(label(caption, "small"))
    return w


def _section(title: str, color: str, soft: str) -> Tuple[QFrame, QVBoxLayout]:
    box = QFrame()
    box.setObjectName("Section")
    box.setStyleSheet(f"QFrame#Section {{ background: {soft}; border: 1px solid {color}33; border-radius: 8px; }}")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(6)
    t = label(title)
    t.setStyleSheet(f"color: {color}; font-weight: 700;")
    lay.addWidget(t)
    return box, lay


def _line(text: str, small: bool = False) -> QWidget:
    lbl = label(text, "small" if small else None, wrap=True, selectable=True)
    return lbl


def _clean(msg: str) -> str:
    return msg[len("Warning: "):] if msg.startswith("Warning: ") else msg


def _group_missing(missing: List[dict], kind: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for item in missing:
        if item.get("kind") == kind:
            parts = out.setdefault(item.get("name") or "?", [])
            if item.get("part") and item["part"] not in parts:
                parts.append(item["part"])
    return out


class PushResultDialog(QDialog):
    def __init__(self, result: Optional[OdooPushResult], odoo_url: str, icon,
                 error_text: str = "", parent=None,
                 create_vendors: Optional[Callable[[List[dict]], Tuple[int, int, List[str]]]] = None,
                 create_materials: Optional[Callable[[List[dict]], Tuple[int, int, List[str]]]] = None,
                 create_workcenters: Optional[Callable[[List[dict]], Tuple[int, int, List[str]]]] = None):
        super().__init__(parent)
        self.setWindowTitle("Push to Odoo")
        self.setWindowIcon(icon)
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setStyleSheet(f"QDialog {{ background: {C.CARD}; }}")
        self.result = result
        self.odoo_url = odoo_url

        if result is None or (not result.success and not result.cancelled):
            kind = "failed"
        elif result.cancelled:
            kind = "cancelled"
        elif result.errors or result.skipped_products:
            kind = "partial"
        elif getattr(result, "warnings", None) or getattr(result, "missing", None):
            kind = "warn"
        else:
            kind = "ok"
        self.kind = kind

        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 24, 26, 20)
        lay.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(_ResultBadge(kind), 0, Qt.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title_text = {
            "ok": "Push completed",
            "partial": "Push completed with some items skipped",
            "warn": "Push completed - a few details need attention",
            "cancelled": "Push cancelled",
            "failed": "Push failed",
        }[kind]
        titles.addWidget(label(title_text, "h2"))
        sub = {
            "ok": "Everything was sent to Odoo.",
            "partial": "Most items were sent. The skipped ones are listed below.",
            "warn": "All products and BoMs were sent. Some values could not be set - see below.",
            "cancelled": "Stopped at your request. Nothing already sent was undone.",
            "failed": "Nothing could be completed. Details below.",
        }[kind]
        titles.addWidget(label(sub, "muted", wrap=True))
        head.addLayout(titles, 1)
        lay.addLayout(head)

        errors: List[str] = []
        if result is not None:
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            tiles = [
                (result.created_products, "products created", C.GREEN, C.GREEN_SOFT),
                (result.updated_products, "products updated", C.BLUE, C.BLUE_SOFT),
                (result.total_boms_created, "BoMs created", C.BRAND, C.BRAND_SOFT),
                (result.images_synced, "images synced", C.SLATE, C.SLATE_SOFT),
                (result.attachments_synced, "files attached", C.SLATE, C.SLATE_SOFT),
                (result.skipped_products, "skipped", C.RED if result.skipped_products else C.SLATE,
                 C.RED_SOFT if result.skipped_products else C.SLATE_SOFT),
            ]
            for i, (v, cap, fg, bg) in enumerate(tiles):
                grid.addWidget(_tile(v, cap, fg, bg), i // 3, i % 3)
            lay.addLayout(grid)
            errors = list(result.errors)
        if error_text:
            errors = [error_text] + errors

        warnings = [_clean(w) for w in (getattr(result, "warnings", None) or [])] if result else []
        missing = list(getattr(result, "missing", None) or []) if result else []
        notes = list(getattr(result, "notes", None) or []) if result else []
        self._missing = missing
        self._create_vendors = create_vendors

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(10)
        copy_lines: List[str] = []

        # 1) Vendors not found - with a one-click fix
        vendors = _group_missing(missing, "vendor")
        if vendors:
            box, vl = _section(f"Vendors not found in Odoo ({len(vendors)})", C.AMBER, C.AMBER_SOFT)
            vl.addWidget(_line("These parts were sent, but their vendor line was not added because the "
                               "vendor does not exist in Odoo:", small=True))
            for name, parts in vendors.items():
                shown = ", ".join(parts[:4]) + (f" +{len(parts) - 4} more" if len(parts) > 4 else "")
                vl.addWidget(_line(f"•  {name}  —  {len(parts)} part{'s' if len(parts) != 1 else ''}: {shown}"))
                copy_lines.append(f"Vendor not found: {name} (parts: {', '.join(parts)})")
            row = QHBoxLayout()
            n = len(vendors)
            self.create_button = button(
                f"Create {n} vendor{'s' if n != 1 else ''} and add vendor lines", variant="primary",
                icon=make_icon("check", "#FFFFFF"), on_click=self._create_missing_vendors)
            self.create_button.setVisible(create_vendors is not None)
            row.addWidget(self.create_button)
            row.addStretch(1)
            vl.addLayout(row)
            self.create_status = _line("Or create them in Odoo (Contacts), fix the names in Inventor, or turn on "
                                       "“Create missing vendors automatically” in the tray menu (Settings).",
                                       small=True)
            vl.addWidget(self.create_status)
            bl.addWidget(box)

        # 1b) Raw materials not found - with a one-click fix
        self._create_materials = create_materials
        materials = _group_missing(missing, "material")
        if materials:
            box, ml = _section(f"Raw materials not found in Odoo ({len(materials)})", C.AMBER, C.AMBER_SOFT)
            ml.addWidget(_line("These parts were sent, but the raw material was not added to their BoM "
                               "because the product does not exist in Odoo:", small=True))
            for name, parts in materials.items():
                units = sorted({(i.get("uom") or (None, ""))[1] or "material's unit"
                                for i in missing if i.get("kind") == "material" and i.get("name") == name})
                shown = ", ".join(parts[:4]) + (f" +{len(parts) - 4} more" if len(parts) > 4 else "")
                ml.addWidget(_line(f"•  {name}  ({', '.join(units)})  —  {len(parts)} "
                                   f"part{'s' if len(parts) != 1 else ''}: {shown}"))
                copy_lines.append(f"Raw material not found: {name} (parts: {', '.join(parts)})")
            mrow = QHBoxLayout()
            n = len(materials)
            self.material_button = button(
                f"Create {n} raw material{'s' if n != 1 else ''} and add BoM lines", variant="primary",
                icon=make_icon("check", "#FFFFFF"), on_click=self._create_missing_materials)
            self.material_button.setVisible(create_materials is not None)
            mrow.addWidget(self.material_button)
            mrow.addStretch(1)
            ml.addLayout(mrow)
            self.material_status = _line("Or create them in Odoo (Inventory › Products), fix the names in "
                                         "Inventor, or turn on “Create missing raw materials automatically” "
                                         "in the tray menu (Settings).", small=True)
            ml.addWidget(self.material_status)
            bl.addWidget(box)

        # 1c) Work centers not found (BoM operations) - with a one-click fix
        self._create_workcenters = create_workcenters
        workcenters = _group_missing(missing, "workcenter")
        if workcenters:
            box, wl = _section(f"Work centers not found in Odoo ({len(workcenters)})", C.AMBER, C.AMBER_SOFT)
            wl.addWidget(_line("These parts were sent, but the operation was not added to their BoM because "
                               "the work center does not exist in Odoo:", small=True))
            for name, parts in workcenters.items():
                shown = ", ".join(parts[:4]) + (f" +{len(parts) - 4} more" if len(parts) > 4 else "")
                wl.addWidget(_line(f"•  {name}  —  {len(parts)} part{'s' if len(parts) != 1 else ''}: {shown}"))
                copy_lines.append(f"Work center not found: {name} (parts: {', '.join(parts)})")
            wrow = QHBoxLayout()
            n = len(workcenters)
            self.workcenter_button = button(
                f"Create {n} work center{'s' if n != 1 else ''} and add operations", variant="primary",
                icon=make_icon("check", "#FFFFFF"), on_click=self._create_missing_workcenters)
            self.workcenter_button.setVisible(create_workcenters is not None)
            wrow.addWidget(self.workcenter_button)
            wrow.addStretch(1)
            wl.addLayout(wrow)
            self.workcenter_status = _line("Or create them in Odoo (Manufacturing › Configuration › Work Centers), "
                                           "fix the names in Inventor, or turn on “Create missing work centers "
                                           "automatically” in the tray menu (Settings).", small=True)
            wl.addWidget(self.workcenter_status)
            bl.addWidget(box)

        # 2) Categories not found
        cats = _group_missing(missing, "category")
        if cats:
            box, cl = _section(f"Product categories not found in Odoo ({len(cats)})", C.AMBER, C.AMBER_SOFT)
            for name, parts in cats.items():
                shown = ", ".join(parts[:4]) + (f" +{len(parts) - 4} more" if len(parts) > 4 else "")
                cl.addWidget(_line(f"•  {name}  —  {len(parts)} part{'s' if len(parts) != 1 else ''}: {shown}"))
                copy_lines.append(f"Category not found: {name} (parts: {', '.join(parts)})")
            cl.addWidget(_line("The category was left unchanged. Create it in Odoo (Inventory › Configuration › "
                               "Product Categories) with exactly this name and push again.", small=True))
            bl.addWidget(box)

        # 3) Errors
        if errors:
            box, el = _section(f"Errors ({len(errors)})", C.RED, C.RED_SOFT)
            for e in errors:
                el.addWidget(_line(e))
                copy_lines.append(f"Error: {e}")
            bl.addWidget(box)

        # 4) Other warnings
        if warnings:
            box, wl = _section(f"Warnings ({len(warnings)})", C.AMBER, "#FFFBF3")
            for w in warnings:
                wl.addWidget(_line(f"•  {w}"))
                copy_lines.append(f"Warning: {w}")
            bl.addWidget(box)

        # 5) Done in Odoo
        if notes:
            box, nl = _section("Also done in Odoo", C.GREEN, C.GREEN_SOFT)
            for n_ in notes:
                nl.addWidget(_line(f"✓  {n_}"))
                copy_lines.append(n_)
            bl.addWidget(box)

        self._errors = copy_lines
        if copy_lines:
            lay.addWidget(label("DETAILS", "section"))
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(body)
            scroll.setMinimumHeight(min(320, body.sizeHint().height() + 8))
            scroll.setMaximumHeight(320)
            lay.addWidget(scroll)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        if self._errors:
            buttons.addWidget(button("Copy details", on_click=self._copy))
        buttons.addStretch(1)
        bom_id = getattr(result, "bom_id", None) if result is not None else None
        tmpl_id = getattr(result, "root_product_tmpl_id", None) if result is not None else None
        if bom_id and odoo_url:
            url = f"{odoo_url.rstrip('/')}/web#id={bom_id}&model=mrp.bom&view_type=form"
            buttons.addWidget(button("Open BoM in Odoo", icon=make_icon("external", C.INK_2),
                                     on_click=lambda: QDesktopServices.openUrl(QUrl(url))))
        elif tmpl_id and odoo_url:
            purl = f"{odoo_url.rstrip('/')}/web#id={tmpl_id}&model=product.template&view_type=form"
            buttons.addWidget(button("Open product in Odoo", icon=make_icon("external", C.INK_2),
                                     on_click=lambda: QDesktopServices.openUrl(QUrl(purl))))
        close = button("Close" if kind in ("ok", "partial", "warn") else "Back to review", variant="primary",
                       on_click=self.accept)
        close.setDefault(True)
        buttons.addWidget(close)
        lay.addLayout(buttons)

    def _copy(self):
        QApplication.clipboard().setText("\n".join(self._errors))

    def _create_missing_materials(self):
        if self._create_materials is None:
            return
        self.material_button.setEnabled(False)
        self.material_button.setText("Creating…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            created, lines, errors = self._create_materials(self._missing)
        except Exception as exc:
            created, lines, errors = 0, 0, [str(exc)]
        finally:
            QApplication.restoreOverrideCursor()
        if errors and not lines:
            self.material_button.setEnabled(True)
            self.material_button.setText("Try again")
            self.material_status.setText("Could not finish: " + "; ".join(errors[:3]))
            self.material_status.setStyleSheet(f"color: {C.RED}; font-size: 9pt;")
            return
        self.material_button.hide()
        text = (f"✓  Created {created} raw material{'s' if created != 1 else ''} in Odoo and added "
                f"{lines} BoM line{'s' if lines != 1 else ''}.")
        if errors:
            text += "  Not added: " + "; ".join(errors[:3])
        self.material_status.setText(text)
        self.material_status.setStyleSheet(f"color: {C.GREEN if not errors else C.AMBER}; font-weight: 600;")

    def _create_missing_workcenters(self):
        if self._create_workcenters is None:
            return
        self.workcenter_button.setEnabled(False)
        self.workcenter_button.setText("Creating…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            created, added, errors = self._create_workcenters(self._missing)
        except Exception as exc:
            created, added, errors = 0, 0, [str(exc)]
        finally:
            QApplication.restoreOverrideCursor()
        if errors and not added:
            self.workcenter_button.setEnabled(True)
            self.workcenter_button.setText("Try again")
            self.workcenter_status.setText("Could not finish: " + "; ".join(errors[:3]))
            self.workcenter_status.setStyleSheet(f"color: {C.RED}; font-size: 9pt;")
            return
        self.workcenter_button.hide()
        text = (f"✓  Created {created} work center{'s' if created != 1 else ''} in Odoo and added "
                f"{added} operation{'s' if added != 1 else ''}.")
        if errors:
            text += "  Not added: " + "; ".join(errors[:3])
        self.workcenter_status.setText(text)
        self.workcenter_status.setStyleSheet(f"color: {C.GREEN if not errors else C.AMBER}; font-weight: 600;")

    def _create_missing_vendors(self):
        if self._create_vendors is None:
            return
        self.create_button.setEnabled(False)
        self.create_button.setText("Creating…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            created, lines, errors = self._create_vendors(self._missing)
        except Exception as exc:
            created, lines, errors = 0, 0, [str(exc)]
        finally:
            QApplication.restoreOverrideCursor()
        if errors:
            self.create_button.setEnabled(True)
            self.create_button.setText("Try again")
            self.create_status.setText("Could not finish: " + "; ".join(errors[:3]))
            self.create_status.setStyleSheet(f"color: {C.RED}; font-size: 9pt;")
        else:
            self.create_button.hide()
            self.create_status.setText(
                f"✓  Created {created} vendor{'s' if created != 1 else ''} in Odoo and added "
                f"{lines} vendor line{'s' if lines != 1 else ''}.")
            self.create_status.setStyleSheet(f"color: {C.GREEN}; font-weight: 600;")

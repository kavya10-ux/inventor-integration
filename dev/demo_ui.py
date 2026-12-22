"""Offscreen UI demo with fake Inventor/Odoo data - renders screenshots.

    QT_QPA_PLATFORM=offscreen python dev/demo_ui.py out_dir
Also runnable on Windows without Inventor/Odoo:  python dev/demo_ui.py --show
"""
import sys, types, os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for mod in ("pythoncom", "win32com", "win32com.client", "pywintypes", "win32api"):
    sys.modules.setdefault(mod, types.ModuleType(mod))
sys.modules["win32com"].client = sys.modules["win32com.client"]

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
app = QApplication(sys.argv)
from tray_odoo_app.theme import apply_palette, build_stylesheet
apply_palette(app); app.setStyleSheet(build_stylesheet())
from tray_odoo_app.models import AppConfig, AssemblyDocument, ComponentNode, OdooPushResult
from tray_odoo_app.tray_app import build_app_icon

import tempfile
BASE = os.path.join(tempfile.gettempdir(), "inventor_demo")
os.makedirs(BASE, exist_ok=True)
SEP = "\\" if os.name == "nt" else "/"
_n = [0]
def node(pn, desc, mat="", asm=False, children=(), qty=1, pn_missing=True, extra=None):
    _n[0] += 1
    ext = ".iam" if asm else ".ipt"
    props = {"Description": desc, "Part Number": pn, "Mass": "2.35", "Revision Number": "B",
             "Designer": "JT", "Stock Number": "", "Vendor": "", "Creation Time": "2026-04-15"}
    if mat: props["Material"] = mat
    for k in ["5.2.5 - 9200 Air Drill - 14 mts.", "5.3.4 - SP3 Air Drill - 14 mts.", "5.5.4 - Tigon - 8 mts.", "6.1.4 - SP3 Air Planter - 14 mts."]:
        props[k] = "Aplica"
    props.update(extra or {})
    warnings = []
    if pn_missing: warnings.append("Part Number missing; using filename")
    if not mat and not asm: warnings.append("Material not set")
    n = ComponentNode(node_id=str(_n[0]), filename=pn+ext, path=f"{BASE}{SEP}{pn}{ext}", configuration="[Primary]",
        part_number=pn, description=desc, revision="B", material=mat, cost="", uom="", vendor="", status="", project="",
        date_completed="", file_ext=ext.lower(), qty=qty, warnings=warnings, raw_props=props, children=list(children), is_assembly=asm)
    return n

children = [
    node("2206912", "2206912"),
    node("4008067-1", "Caja rodamiento sub-conjunto", asm=True, children=[
        node("3008307", "Chapa laminada 3mm", "CHAPA LAMINADA"), node("3008307", "Chapa laminada 3mm", "CHAPA LAMINADA"),
        node("3008308", "Chapa laminada 5mm", "CHAPA LAMINADA"), node("3008308", "Chapa laminada 5mm", "CHAPA LAMINADA"), node("3008308", "Chapa laminada 5mm", "CHAPA LAMINADA"),
        node("3000502", "Caja rodamiento", "FUNDICIÓN A"), node("3008096-1", "Cañón conf. 16", "CAÑ CONF 16")]),
    node("5680003", "Eje sub-conjunto", asm=True, children=[node("2144904", "Anillo de sello", "Caucho natural"), node("2140502", "Eje motriz", "AISI 1010 Barra"), node("2140777", "2140777")]),
    node("5680110", "Tapa sub-conjunto", asm=True, children=[node("2206955", "Tornillo M10x40", "Acero 8.8", qty=1), node("2206956", "Arandela M10", "Acero")]),
    node("2206960", "Soporte lateral", "AISI 1020"),
]
assembly = AssemblyDocument(source_mode="active", filename="5680207.iam", full_path=f"{BASE}{SEP}5680207.iam",
    configuration="[Primary]", part_number="5680207", description="Caja reductora principal",
    properties={"Description": "Caja reductora principal", "Part Number": "5680207"}, children=children)

def _demo_previews():
    """Sidecar preview images so the thumbnail panel has something to show."""
    from PySide6.QtGui import QPixmap, QPainter, QColor, QLinearGradient
    from PySide6.QtCore import QRectF, QPointF
    for pn, col in (("5680207", "#8A93A6"), ("4008067-1", "#9AA3B5")):
        pm = QPixmap(400, 300); pm.fill(QColor("white"))
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        g = QLinearGradient(QPointF(0, 0), QPointF(400, 300)); g.setColorAt(0, QColor("#D9DDE6")); g.setColorAt(1, QColor(col))
        p.setBrush(g); p.setPen(QColor("#6B7385"))
        p.drawRoundedRect(QRectF(90, 70, 220, 160), 18, 18)
        p.setBrush(QColor("#B9BFCB")); p.drawEllipse(QRectF(155, 105, 90, 90))
        p.setBrush(QColor("#EEF0F4")); p.drawEllipse(QRectF(185, 135, 30, 30))
        p.setBrush(QColor("#C0392B")); p.drawRect(QRectF(80, 225, 240, 18))
        p.setBrush(QColor("#3F6FD8")); p.drawRoundedRect(QRectF(310, 140, 60, 20), 4, 4)
        p.end(); pm.save(os.path.join(BASE, pn + ".png"))
_demo_previews()


class FakeOdoo:
    def list_writable_fields(self, model):
        f = {"name": "Name", "default_code": "Internal Reference", "barcode": "Barcode", "weight": "Weight",
             "volume": "Volume", "standard_price": "Cost", "description": "Description", "description_purchase": "Purchase Description",
             "x_material": "Material", "x_revision": "Revision", "sale_ok": "Can be Sold", "purchase_ok": "Can be Purchased"}
        return {k: {"string": v, "type": "char"} for k, v in f.items()}
    def search_read(self, *a, **k): return []

class FakeMapping:
    def __init__(self): self.m = {"Description": "name", "Part Number": "default_code"}
    def load_mapping(self): return dict(self.m)
    def save_mapping(self, m): self.m = dict(m)

class FakeSync:
    mapping_service = FakeMapping()
    def test_connection(self, config): return FakeOdoo()
    def _prefetch_existing_templates(self, odoo, codes):
        existing = ["5680207", "4008067-1", "3008307", "3008308", "2140502", "5680110", "2206955"]
        return {c: {"id": 100 + i, "name": ("Old name " + c) if c == "4008067-1" else c, "default_code": c} for i, c in enumerate(codes) if c in existing}
    snap = None  # optional callback(i) for screenshots
    def push_selected_bom(self, config, assembly, selection, cad_app, progress_cb, attachment_keys, cancel_check):
        import time
        from tray_odoo_app.review_model import build_rows, unique_rows
        codes = list(dict.fromkeys(r.part_number for r in unique_rows(build_rows(assembly))))
        total = len(codes) + 4
        progress_cb("Connecting to Odoo...")
        for i, c in enumerate(codes, start=1):
            if cancel_check and cancel_check():
                progress_cb("Push cancelled - stopping before further products are created.")
                return OdooPushResult(success=False, cancelled=True, created_products=i - 1)
            progress_cb(f"Product {i}/{len(codes)}: [{c}] x", i - 1, total)
            if c == "2140777":
                progress_cb(f"Product {i}/{len(codes)} FAILED: [{c}] - skipped", i, total)
                continue
            time.sleep(0.25 if "--show" in sys.argv else 0.04)
            progress_cb(f"Product {i}/{len(codes)} done: [{c}]", i, total)

        return OdooPushResult(success=True, bom_id=42, created_products=6, updated_products=7, total_boms_created=4,
                              images_synced=11, attachments_synced=len(attachment_keys), skipped_products=1,
                              errors=["Product [2140777] skipped: duplicate default_code"])

class FakeResolver:
    class connector:
        @staticmethod
        def connect(): raise RuntimeError("no Inventor in demo")

config = AppConfig(odoo_url="https://edu-inventor.odoo.com", db="edu-inventor", username="user@example.com", password="x")
icon = build_app_icon()

def shoot(w, name, out):
    w.show(); app.processEvents(); app.processEvents()
    w.grab().save(str(Path(out) / name))

if __name__ == "__main__":
    from tray_odoo_app.review_dialog import AssemblyReviewDialog
    from tray_odoo_app.selection_service import BomSelectionService
    from tray_odoo_app.login_dialog import OdooLoginDialog
    from tray_odoo_app.progress_dialog import ProgressDialog
    from tray_odoo_app.result_dialog import PushResultDialog
    from tray_odoo_app.config_service import ConfigService
    dlg = AssemblyReviewDialog(config, assembly, FakeSync(), BomSelectionService(), FakeResolver(), icon)
    if "--show" in sys.argv:
        dlg.exec(); sys.exit()
    out = sys.argv[1]
    dlg.resize(1440, 880)
    it = dlg.parts_page.tree.topLevelItem(0).child(1)
    dlg.parts_page.tree.setCurrentItem(it)
    dlg.parts_page._set_attach(dlg.root_row.key, __import__("PySide6.QtCore").QtCore.Qt.Checked)
    shoot(dlg, "1_review_parts.png", out)
    dlg.parts_page.set_issue_filter(dlg.parts_page.issue_groups[1]); shoot(dlg, "2_review_filtered.png", out)
    dlg.parts_page.set_issue_filter(None)
    dlg._show_page(1); shoot(dlg, "3_field_mapping.png", out)
    dlg.mapping_page.accept_suggestions(); shoot(dlg, "3b_field_mapping_changed.png", out)
    dlg._show_page(2); shoot(dlg, "4_summary.png", out)
    # live push screenshots (progress window with details + live review).
    # The push runs on a worker thread now - drive the UI loop here.
    import time as _t
    sync = FakeSync()
    dlg.sync_service = sync
    import tray_odoo_app.review_dialog as rv
    class R(rv.PushResultDialog):
        def exec(self): shoot(self, "7_result.png", out); return 0
    rv.PushResultDialog = R
    dlg.mapping_page.save()
    dlg.on_push_clicked()
    shot = False
    while dlg._pushing:
        app.processEvents(); _t.sleep(0.01)
        pd = dlg._progress
        if not shot and pd is not None and (pd.percent() or 0) >= 45:
            pd._reveal(); pd.toggle_details(True); app.processEvents()
            shoot(pd, "6_progress.png", out); dlg._show_page(0); shoot(dlg, "8_review_during_push.png", out)
            shot = True
    for _ in range(5): app.processEvents()
    shoot(dlg, "9_review_after_push.png", out)
    login = OdooLoginDialog(config, ConfigService(Path(out) / "cfg.json"), FakeSync(), icon)
    login._show_error(Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "")
    shoot(login, "5_login.png", out)
    print("ok")

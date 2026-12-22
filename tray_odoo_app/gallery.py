"""Rotating gallery of 3D model renders (login panel + splash window).

Images + captions live in ``assets/models/`` (bundled into the exe as
``tray_odoo_app/models/``) and are listed in ``models.json``:

    [{"file": "turbofan.png", "title": "Turbofan engine", "category": "Aerospace"}, ...]

Add a model = drop a transparent PNG into that folder and add a line to
``models.json`` (files not listed there are picked up too, titled from
the file name).

Selection: every time a window opens (login, or the splash at the start
of each sync) it shows ONE random model, never the one shown last
(remembered in QSettings across app starts). No rotation inside a window.
"""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QObject, QSettings, QTimer, Signal
from PySide6.QtGui import QPixmap

_HERE = Path(__file__).resolve().parent
_FOLDERS = [_HERE / "models", _HERE.parent / "assets" / "models"]
_SETTINGS = ("Aktiv Software", "Inventor Connector")


class ModelItem:
    def __init__(self, path: Path, title: str, category: str):
        self.path = path
        self.title = title
        self.category = category
        self._pixmap: Optional[QPixmap] = None

    @property
    def pixmap(self) -> Optional[QPixmap]:
        if self._pixmap is None:
            pm = QPixmap(str(self.path))
            self._pixmap = pm if not pm.isNull() else QPixmap()
        return self._pixmap if not self._pixmap.isNull() else None


class Gallery:
    _instance: "Gallery | None" = None

    def __init__(self):
        self.items: List[ModelItem] = []
        folder = next((f for f in _FOLDERS if f.is_dir()), None)
        if folder is None:
            return
        listed = set()
        manifest = folder / "models.json"
        if manifest.exists():
            try:
                for entry in json.loads(manifest.read_text(encoding="utf-8")):
                    p = folder / entry["file"]
                    if p.exists():
                        self.items.append(ModelItem(p, entry.get("title", p.stem), entry.get("category", "")))
                        listed.add(p.name.lower())
            except Exception:
                pass
        for p in sorted(folder.glob("*.png")):
            if p.name.lower() not in listed:
                self.items.append(ModelItem(p, p.stem.replace("_", " ").title(), ""))

    @classmethod
    def instance(cls) -> "Gallery":
        if cls._instance is None:
            cls._instance = Gallery()
        return cls._instance

    def __len__(self):
        return len(self.items)

    def take_index(self) -> int:
        """A random model for this window - never the one shown last
        (remembered across app starts), so every open / every sync shows
        a different model and login + splash never match."""
        if not self.items:
            return 0
        settings = QSettings(*_SETTINGS)
        try:
            last = int(settings.value("gallery/last", -1))
        except (TypeError, ValueError):
            last = -1
        choices = [i for i in range(len(self.items)) if i != last] or [0]
        idx = random.choice(choices)
        settings.setValue("gallery/last", idx)
        return idx


class Slideshow(QObject):
    """Cross-fading cursor over the gallery. Owners repaint on ``changed``
    and draw ``previous`` at (1 - fade) and ``current`` at ``fade``."""

    changed = Signal()

    def __init__(self, interval_ms: int = 0, step: int = 1, parent=None):
        super().__init__(parent)
        self.gallery = Gallery.instance()
        self.step = max(1, step)            # jump by 2 -> login/splash stay apart
        self.index = self.gallery.take_index()
        self.previous: Optional[ModelItem] = None
        self.fade = 1.0
        self._hold = QTimer(self)
        self._hold.timeout.connect(self.advance)
        self._anim = QTimer(self)
        self._anim.timeout.connect(self._tick)
        # interval_ms = 0 (default): one random model per window, no rotation.
        if interval_ms > 0 and len(self.gallery) > 1:
            self._hold.start(interval_ms)

    @property
    def current(self) -> Optional[ModelItem]:
        if not self.gallery.items:
            return None
        return self.gallery.items[self.index % len(self.gallery)]

    def advance(self):
        if len(self.gallery) < 2:
            return
        self.previous = self.current
        self.index = (self.index + self.step) % len(self.gallery)
        self.fade = 0.0
        self._anim.start(16)

    def _tick(self):
        self.fade = min(1.0, self.fade + 0.045)
        if self.fade >= 1.0:
            self._anim.stop()
            self.previous = None
        self.changed.emit()

    def stop(self):
        self._hold.stop()
        self._anim.stop()


def paint_model(painter, rect, slideshow: Slideshow, anchor: str = "center") -> None:
    """Draw the slideshow's current model (cross-fading from the previous
    one) fitted into ``rect``. ``anchor``: "center" or "bottom-right"."""
    from PySide6.QtCore import QRectF, Qt

    def draw(item: Optional[ModelItem], opacity: float):
        if item is None or opacity <= 0:
            return
        pm = item.pixmap
        if pm is None:
            return
        scaled = pm.size().scaled(rect.size().toSize(), Qt.KeepAspectRatio)
        if anchor == "bottom-right":
            x = rect.right() - scaled.width()
            y = rect.bottom() - scaled.height()
        else:
            x = rect.center().x() - scaled.width() / 2
            y = rect.center().y() - scaled.height() / 2
        painter.save()
        painter.setOpacity(opacity)
        painter.setRenderHint(painter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(QRectF(x, y, scaled.width(), scaled.height()), pm, QRectF(pm.rect()))
        painter.restore()

    if slideshow.previous is not None and slideshow.fade < 1.0:
        draw(slideshow.previous, 1.0 - slideshow.fade)
        draw(slideshow.current, slideshow.fade)
    else:
        draw(slideshow.current, 1.0)

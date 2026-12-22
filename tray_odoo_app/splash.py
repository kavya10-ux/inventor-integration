"""Branded splash-style progress window (used while reading the assembly).

Frameless, rounded brand-colour card with the logo, product name, version
and a live status line; the 3D model picture deliberately breaks out of
the card on the right, like a CAD application's start-up screen.

Drop-in for ProgressDialog in the CAD-read flow: same public methods
(set_status / set_progress / set_steps / set_active_step / enable_cancel /
enable_minimize / show_after_delay / finish / is_cancel_requested /
restore / is_minimized / percent).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QDialog, QToolButton

from .theme import C
from .ui_widgets import paint_brand_logo

APP_NAME = "Inventor Connector"
APP_VERSION = "1.0"

_HERE = Path(__file__).resolve().parent
_MODEL_CANDIDATES = [
    _HERE / "splash_model.png",
    _HERE.parent / "assets" / "splash_model.png",
    _HERE / "login_hero.png",
    _HERE.parent / "assets" / "login_hero.png",
]

# Geometry (logical px)
WIN_W, WIN_H = 720, 420
CARD = QRectF(0, 50, 560, 290)          # the rounded brand card
# Model placement (see _model_rect): fitted into MODEL_MAX_W x MODEL_MAX_H,
# ~62% of its width on the card, the rest breaking out to the right, and
# hanging below the card's bottom edge.
MODEL_MAX_W, MODEL_MAX_H = 400, 318
INSIDE_FRACTION = 0.62
TEXT_RIGHT = 300          # never cover the text column
MODEL_BOTTOM_GAP = 6


class SplashProgress(QDialog):
    def __init__(self, title: str, icon, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(icon)
        self.setModal(True)
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowSystemMenuHint
                            | Qt.WindowMinimizeButtonHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(WIN_W, WIN_H)

        self._title = title
        self._status = "Starting…"
        self._percent: Optional[int] = None
        self._current = 0
        self._total = 0
        self._anim = 0.0
        self._cancel_requested = False
        self._allow_close = False
        self._shown_at = None
        self._reveal_timer = None
        self._drag_from = None
        self._finished = False
        # Live picture of the model being read (see set_live_model).
        self._live_model: Optional[QPixmap] = None
        self._live_name = ""
        self._live_kind = ""
        self._live_pending = False
        self._live_job = None
        self._reveal_wait_until = None
        self._fade_from: Optional[QPixmap] = None
        self._fade = 1.0
        self._fade_timer = None

        # Rotating 3D models (shared, synced counter with the login panel);
        # falls back to a single picture when no gallery is installed.
        from .gallery import Gallery, Slideshow  # noqa: WPS433

        self.slideshow = None
        if len(Gallery.instance()):
            self.slideshow = Slideshow(parent=self)
            self.slideshow.changed.connect(self.update)
            self.slideshow._hold.timeout.connect(self.update)
        self.model: Optional[QPixmap] = None
        for candidate in ([] if self.slideshow is not None else _MODEL_CANDIDATES):
            if candidate.exists():
                pm = QPixmap(str(candidate))
                if not pm.isNull():
                    self.model = pm
                    break

        btn_style = (
            "QToolButton { color: rgba(255,255,255,0.85); background: transparent; border: none;"
            " font-size: 13pt; border-radius: 4px; }"
            "QToolButton:hover { background: rgba(255,255,255,0.16); color: #FFFFFF; }"
        )
        self.min_button = QToolButton(self)
        self.min_button.setText("–")
        self.min_button.setToolTip("Minimize - reading continues")
        self.min_button.setStyleSheet(btn_style)
        self.min_button.setGeometry(int(CARD.right()) - 70, int(CARD.top()) + 12, 28, 26)
        self.min_button.clicked.connect(self.minimize_to_taskbar)
        self.min_button.setVisible(False)
        self.close_button = QToolButton(self)
        self.close_button.setText("✕")
        self.close_button.setToolTip("Cancel")
        self.close_button.setStyleSheet(btn_style)
        self.close_button.setGeometry(int(CARD.right()) - 38, int(CARD.top()) + 12, 28, 26)
        self.close_button.clicked.connect(self._on_cancel_clicked)
        self.close_button.setVisible(False)

        self._tick = QTimer(self)
        self._tick.timeout.connect(self._advance_anim)
        self._tick.start(50)

    # ── painting ───────────────────────────────────────────────────────
    _BAR = QRectF(CARD.left() + 28, CARD.top() + 178, 230, 4)
    _DYNAMIC = QRectF(CARD.left() + 20, CARD.top() + 142, 250, 60)   # status + bar + counter

    def _advance_anim(self):
        if self._percent is None and self.isVisible():
            self._anim = (self._anim + 0.03) % 1.0
            self.update(self._DYNAMIC.toRect())

    def _static_layer(self) -> QPixmap:
        """Everything that doesn't change while reading (card, logo,
        texts, 3D model) rendered ONCE into a cached pixmap - repaints
        then only draw the status line and the bar on top."""
        dpr = self.devicePixelRatioF()
        cached = getattr(self, "_static_cache", None)
        if cached is not None and abs(cached.devicePixelRatio() - dpr) < 0.01:
            return cached
        pm = QPixmap(int(WIN_W * dpr), int(WIN_H * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(CARD, 10, 10)
        grad = QLinearGradient(CARD.topLeft(), CARD.bottomRight())
        grad.setColorAt(0.0, QColor("#2A3C93"))
        grad.setColorAt(1.0, QColor(C.BRAND))
        p.fillPath(path, grad)
        # subtle dotted motif, echoing the logo
        p.save()
        p.setClipPath(path)
        p.setPen(Qt.NoPen)
        for i in range(14):
            for j in range(7):
                p.setBrush(QColor(255, 255, 255, 10 + (j * 3)))
                p.drawEllipse(QPointF(CARD.left() + 300 + i * 18, CARD.top() + 40 + j * 36), 2.2, 2.2)
        p.restore()
        paint_brand_logo(p, QRectF(CARD.left() + 26, CARD.top() + 24, 150, 37))
        f = QFont(self.font()); f.setPointSizeF(15); f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QPointF(CARD.left() + 28, CARD.top() + 100), APP_NAME)
        f2 = QFont(self.font()); f2.setPointSizeF(11); f2.setBold(True)
        p.setFont(f2)
        p.drawText(QPointF(CARD.left() + 28, CARD.top() + 134), f"Version {APP_VERSION}")
        f5 = QFont(self.font()); f5.setPointSizeF(8)
        p.setFont(f5)
        p.setPen(QColor(255, 255, 255, 150))
        p.drawText(QPointF(CARD.left() + 28, CARD.bottom() - 20), "Aktiv Software · Inventor → Odoo")
        item = self.slideshow.current if self.slideshow is not None else None
        if self._live_model is not None:
            p.setPen(QColor(255, 255, 255, 200))
            caption = p.fontMetrics().elidedText(f"Model: {self._live_name}", Qt.ElideMiddle, 250)
            p.drawText(QPointF(CARD.left() + 28, CARD.bottom() - 38), caption)
            model = self._live_model
        elif item is not None:
            p.setPen(QColor(255, 255, 255, 200))
            p.drawText(QPointF(CARD.left() + 28, CARD.bottom() - 38),
                       f"Model: {item.title}" + (f" · {item.category}" if item.category else ""))
            model = item.pixmap
        else:
            model = self.model
        if model is not None:
            if model is self._live_model:
                self._paint_live_model(p, path, model)
            else:
                p.drawPixmap(self._model_rect(model), model, QRectF(model.rect()))
        p.end()
        self._static_cache = pm
        return pm

    def _paint_live_model(self, p: QPainter, card_path: QPainterPath, model: QPixmap):
        """The real model exactly as in its Inventor preview - no shadow,
        no outline - with only a soft spotlight on the card behind it so
        dark parts stay visible against the indigo."""
        r = self._model_rect(model, live=True)
        src = QRectF(model.rect())
        p.save()
        # Spotlight - on the card only.
        p.setClipPath(card_path)
        radius = max(r.width(), r.height()) * 0.62
        glow = QRadialGradient(r.center(), radius)
        glow.setColorAt(0.0, QColor(255, 255, 255, 78))
        glow.setColorAt(0.5, QColor(255, 255, 255, 30))
        glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(r.center(), radius, radius)
        p.restore()
        # Scale once, with high-quality smoothing, to the exact device
        # pixels it will cover - crisp and with smooth edges.
        dpr = max(1.0, p.device().devicePixelRatioF() if p.device() is not None else 1.0)
        target = r.size().toSize() * dpr
        key = (target.width(), target.height(), model.cacheKey())
        cached = getattr(self, "_live_scaled", None)
        if cached is None or cached[0] != key:
            img = model.toImage().scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            scaled = QPixmap.fromImage(img)
            scaled.setDevicePixelRatio(dpr)
            self._live_scaled = (key, scaled)
        scaled = self._live_scaled[1]
        p.drawPixmap(r.topLeft(), scaled)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        if self._fade_from is not None and self._fade < 1.0:
            p.setOpacity(1.0 - self._fade)
            p.drawPixmap(0, 0, self._fade_from)
            p.setOpacity(self._fade)
            p.drawPixmap(0, 0, self._static_layer())
            p.setOpacity(1.0)
        else:
            p.drawPixmap(0, 0, self._static_layer())
        p.setRenderHint(QPainter.Antialiasing)

        f3 = QFont(self.font()); f3.setPointSizeF(9.5)
        p.setFont(f3)
        p.setPen(QColor(255, 255, 255, 225))
        status = p.fontMetrics().elidedText(self._status, Qt.ElideRight, 250)
        p.drawText(QPointF(CARD.left() + 28, CARD.top() + 160), status)

        bar = self._BAR
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 50))
        p.drawRoundedRect(bar, 2, 2)
        p.setBrush(QColor("#FFFFFF"))
        if self._percent is None:
            w = bar.width() * 0.3
            x = bar.left() + (bar.width() + w) * self._anim - w
            seg = QRectF(max(bar.left(), x), bar.top(), min(w, bar.right() - max(bar.left(), x)), bar.height())
            if seg.width() > 0:
                p.drawRoundedRect(seg, 2, 2)
        else:
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * self._percent / 100.0, bar.height()), 2, 2)
            f4 = QFont(self.font()); f4.setPointSizeF(8.5)
            p.setFont(f4)
            p.setPen(QColor(255, 255, 255, 190))
            p.drawText(QRectF(bar.left(), bar.bottom() + 4, bar.width(), 16), Qt.AlignRight,
                       f"{self._current} of {self._total} · {self._percent}%")
        p.end()

    def _model_rect(self, pm: QPixmap, live: bool = False) -> QRectF:
        """Place the model so it straddles the card's right edge: most of
        it sits on the card and the rest "breaks out" past the right and
        bottom edges - whatever the model's shape (wide or tall)."""
        box = QRectF(0, 0, MODEL_MAX_W, MODEL_MAX_H)
        size = pm.size().scaled(box.size().toSize(), Qt.KeepAspectRatio)
        w, h = float(size.width()), float(size.height())
        if live:
            # Never enlarge beyond the picture's real pixels on this screen
            # (incl. Windows display scaling) - that's what made it blurry.
            limit = 1.05 * pm.width() / max(1.0, self.devicePixelRatioF())
            if w > limit:
                h *= limit / w
                w = limit
        x = CARD.right() - INSIDE_FRACTION * w
        right_margin = 14 if live else 0      # keep the live model (and its shadow) inside the window
        x = max(TEXT_RIGHT, min(x, WIN_W - right_margin - w))
        y = WIN_H - MODEL_BOTTOM_GAP - h
        return QRectF(x, y, w, h)

    # ── dragging (frameless) ───────────────────────────────────────────
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_from = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag_from is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._drag_from = None

    # ── ProgressDialog-compatible API ──────────────────────────────────
    def show_after_delay(self, app, delay_ms: int = 250):
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.timeout.connect(self._reveal)
        self._reveal_timer.start(delay_ms)

    def _reveal(self):
        if self._shown_at is not None or self._finished:
            return
        if self._live_pending:
            # Give the live picture a moment (it's usually ready in well
            # under 0.3 s) so the splash opens with the right model
            # instead of swapping it right after appearing.
            now = time.monotonic()
            if self._reveal_wait_until is None:
                self._reveal_wait_until = now + 0.6
            if now < self._reveal_wait_until:
                QTimer.singleShot(30, self._reveal)
                return
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - WIN_W // 2, geo.center().y() - WIN_H // 2)
        self.show()
        self.raise_()
        self.activateWindow()
        self._shown_at = time.monotonic()

    def finish(self, app, min_visible_ms: int = 400):
        if self._reveal_timer is not None:
            self._reveal_timer.stop()
        if self._shown_at is not None and not self.is_minimized():
            remaining = (min_visible_ms - (time.monotonic() - self._shown_at) * 1000) / 1000
            end = time.monotonic() + max(0.0, remaining)
            while time.monotonic() < end:
                app.processEvents()
        self._finished = True
        self._live_pending = False
        self._tick.stop()
        if self._fade_timer is not None:
            self._fade_timer.stop()
        if self.slideshow is not None:
            self.slideshow.stop()
        self._allow_close = True
        self.accept()

    # ── live model picture ─────────────────────────────────────────────
    def set_live_model(self, path: str, kind: str = "", captured: Optional[str] = None):
        """Show the preview of the file being read instead of a gallery
        model. Built in the background; if it isn't available (no preview,
        or the background can't be removed) the gallery model just stays."""
        try:
            from .splash_preview import LIVE_PREVIEW_ENABLED, LivePreviewJob
        except Exception:
            return
        if not LIVE_PREVIEW_ENABLED or not path:
            return
        import os

        self._live_name = os.path.basename(path)
        self._live_kind = kind or ""
        self._live_pending = True
        job = LivePreviewJob()          # no parent: may outlive the splash
        job.ready.connect(self._on_live_model, Qt.QueuedConnection)
        self._live_job = job
        job.start(path, captured)

    def _on_live_model(self, image):
        self._live_pending = False
        self._live_job = None
        if self._finished or image is None or image.isNull():
            return
        pm = QPixmap.fromImage(image)
        if pm.isNull():
            return
        old = getattr(self, "_static_cache", None)
        self._live_model = pm
        self._static_cache = None
        if self.isVisible() and old is not None:
            # Already on screen with a gallery model: cross-fade (~0.2 s).
            self._fade_from = old
            self._fade = 0.0
            if self._fade_timer is None:
                self._fade_timer = QTimer(self)
                self._fade_timer.timeout.connect(self._advance_fade)
            self._fade_timer.start(30)
        self.update()

    def _advance_fade(self):
        self._fade = min(1.0, self._fade + 0.15)
        if self._fade >= 1.0:
            self._fade_timer.stop()
            self._fade_from = None
        self.update()

    def set_status(self, text: str):
        self._status = text or ""
        self.update(self._DYNAMIC.toRect())

    def set_title(self, text: str):
        self._title = text
        self._update_title()

    def set_progress(self, current: int, total: int):
        if not total or total <= 0:
            self._percent = None
        else:
            current = max(0, min(current, total))
            self._current, self._total = current, total
            self._percent = int(round(100.0 * current / total))
        self._update_title()
        self.update(self._DYNAMIC.toRect())

    def _update_title(self):
        prefix = f"{self._percent}% · " if self._percent is not None else ""
        self.setWindowTitle(prefix + self._title)

    def percent(self):
        return self._percent

    def set_steps(self, names):  # phases are shown through the status line
        pass

    def set_active_step(self, index: int):
        pass

    def mark_all_done(self):
        pass

    def enable_cancel(self, enabled: bool = True):
        self.close_button.setVisible(enabled)

    def enable_minimize(self, enabled: bool = True):
        self.min_button.setVisible(enabled)

    def is_cancel_requested(self) -> bool:
        return self._cancel_requested

    def _on_cancel_clicked(self):
        if self._cancel_requested:
            return
        self._cancel_requested = True
        self.close_button.setEnabled(False)
        self.set_status("Cancelling - finishing the current component…")

    def minimize_to_taskbar(self):
        self.showMinimized()

    def is_minimized(self) -> bool:
        return bool(self.windowState() & Qt.WindowMinimized)

    def restore(self):
        if not self.isVisible():
            return
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def reject(self):
        if self._allow_close:
            super().reject()
        elif self.close_button.isVisible():
            self._on_cancel_clicked()

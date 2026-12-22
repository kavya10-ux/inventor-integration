"""Background loading of part / assembly preview images for the UI.

Uses the same non-Inventor strategies as the push (image_exporter):
  0. on-disk preview cache (preview_cache.py) - instant,
  1. sidecar preview file next to the CAD file,
  2. the Windows shell thumbnail (Explorer's cached preview, provided by
     the Inventor shell extension) - in-process via ctypes, fast.
The Inventor-COM export is deliberately NOT used here: it must run on
the main thread and opens the document, which would freeze the UI.

Work runs on a QThreadPool so selecting a row never blocks; results are
cached per file path for the lifetime of the app.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QPixmap

from .image_exporter import export_windows_shell_thumbnail, find_existing_preview, read_binary_file
from . import preview_cache
from .logger import get_logger

log = get_logger()


def _load_bytes(path: str) -> Optional[bytes]:
    try:
        sidecar = find_existing_preview(path)
        if sidecar:
            data = read_binary_file(sidecar)
            if data:
                return data
        data = export_windows_shell_thumbnail(path, size=512)
        if data:
            preview_cache.put(path, data)
        return data
    except Exception as exc:  # never let a preview break the UI
        log.info("preview failed for %s: %s", path, exc)
        return None


class _Signals(QObject):
    done = Signal(str, object)  # path, bytes | None


class _Job(QRunnable):
    def __init__(self, path: str, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        self.signals.done.emit(self.path, _load_bytes(self.path))


class ThumbnailLoader(QObject):
    _instance: "ThumbnailLoader | None" = None

    def __init__(self):
        super().__init__()
        self._cache: Dict[str, Optional[QPixmap]] = {}
        self._waiting: Dict[str, List[Callable]] = {}
        self._urgent: set = set()
        self._signals = _Signals()
        self._signals.done.connect(self._on_done)  # queued -> main thread
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)  # the shell script uses fixed temp paths

    @classmethod
    def instance(cls) -> "ThumbnailLoader":
        if cls._instance is None:
            cls._instance = ThumbnailLoader()
        return cls._instance

    def cached(self, path: str):
        """(known, pixmap-or-None)."""
        key = (path or "").lower()
        if key in self._cache:
            return True, self._cache[key]
        return False, None

    def request(self, path: str, callback: Callable[[str, Optional[QPixmap]], None]) -> None:
        """Call ``callback(path, pixmap_or_None)`` on the main thread -
        immediately if cached."""
        if not path:
            callback(path, None)
            return
        known, pm = self.cached(path)
        if known:
            callback(path, pm)
            return
        # Disk cache hit (previous run / the push already fetched it):
        # instant, no background job at all.
        data = preview_cache.get(path)
        if data:
            self._on_done(path, data)
            known, pm = self.cached(path)
            callback(path, pm)
            return
        key = path.lower()
        self._waiting.setdefault(key, []).append(callback)
        if key not in self._urgent:
            # Also when a low-priority prefetch for it is still queued:
            # the user is looking at it now, so fetch it ahead of the rest.
            self._urgent.add(key)
            self._pool.start(_Job(path, self._signals), 10)

    def prefetch(self, paths) -> None:
        """Warm the cache in the background (low priority) so selecting a
        row later shows its preview immediately."""
        seen = set()
        for path in paths:
            key = (path or "").lower()
            if not key or key in seen or key in self._cache or key in self._waiting:
                continue
            seen.add(key)
            if preview_cache.get(path):
                continue
            self._waiting[key] = []
            self._pool.start(_Job(path, self._signals), 0)

    def _on_done(self, path: str, data):
        key = path.lower()
        pm = None
        if data:
            pix = QPixmap()
            if pix.loadFromData(data):
                pm = pix
        if key in self._cache and pm is None:
            pm = self._cache[key]          # duplicate job finished later - keep the good result
        self._cache[key] = pm
        self._urgent.discard(key)
        for cb in self._waiting.pop(key, []):
            try:
                cb(path, pm)
            except RuntimeError:
                pass  # widget already deleted

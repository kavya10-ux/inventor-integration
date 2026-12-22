"""Run the Odoo push on a background thread so the UI stays smooth.

Before, the push ran on the UI thread and only repainted between XML-RPC
calls, so every network round trip froze the windows (laggy clicks,
stuttering animations). Now:

* ``PushWorker`` runs ``OdooSyncService.push_selected_bom`` in a QThread;
  progress text arrives in the UI through a queued Qt signal.
* Inventor COM objects belong to the UI thread (STA). The one place
  the push touches Inventor - the last-resort thumbnail export - is
  marshalled back to the UI thread through ``MainThreadInvoker`` (see
  image_exporter.set_main_thread_invoker), which blocks only the worker
  for that call.
"""
from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot

from .logger import get_logger

log = get_logger()


class MainThreadInvoker(QObject):
    """Call a function on the thread that owns this object (the UI thread)
    and return its result to the calling worker thread."""

    _call = Signal(object)

    def __init__(self):
        super().__init__()
        self._call.connect(self._run, Qt.BlockingQueuedConnection)

    @Slot(object)
    def _run(self, box):
        try:
            box["result"] = box["fn"]()
        except Exception as exc:  # re-raised in the worker
            box["error"] = exc

    def __call__(self, fn):
        if QThread.currentThread() is self.thread():
            return fn()
        box = {"fn": fn}
        self._call.emit(box)          # blocks this worker until the UI thread ran it
        if "error" in box:
            raise box["error"]
        return box.get("result")


class PushWorker(QObject):
    progress = Signal(str, int, int)
    finished = Signal(object, str)    # OdooPushResult | None, error text

    def __init__(self, push_fn):
        """``push_fn(progress_cb) -> OdooPushResult``"""
        super().__init__()
        self._push_fn = push_fn

    @Slot()
    def run(self):
        com = False
        try:
            import pythoncom

            pythoncom.CoInitialize()
            com = True
        except Exception:
            pass
        result, error_text = None, ""
        try:
            result = self._push_fn(lambda text, cur=0, tot=0: self.progress.emit(str(text), int(cur or 0), int(tot or 0)))
        except Exception as exc:
            log.exception("push worker raised: %s", exc)
            error_text = f"{exc}\n\n{traceback.format_exc()}"
        finally:
            if com:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass
        self.finished.emit(result, error_text)


def start_push_thread(parent, push_fn, on_progress, on_finished):
    """Create + start the thread. Returns (thread, worker)."""
    thread = QThread(parent)
    worker = PushWorker(push_fn)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.progress.connect(on_progress, Qt.QueuedConnection)
    worker.finished.connect(on_finished, Qt.QueuedConnection)
    worker.finished.connect(thread.quit)
    thread.finished.connect(worker.deleteLater)
    thread.start()
    return thread, worker

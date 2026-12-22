"""Native Windows window icons.

Qt sets window icons itself, but the Windows taskbar sometimes still shows
a generic "window" icon for a process with its own AppUserModelID (and
python.exe's icon without one). Sending WM_SETICON with icons loaded
natively from our .ico fixes the taskbar/Alt-Tab icon for every
top-level window. Installed once as an application-wide event filter.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject

ICO_PATH = Path(__file__).resolve().parent / "aktiv_icon.ico"

_handles = {}


def _load(size_metric: int):
    import ctypes

    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    px = user32.GetSystemMetrics(size_metric)
    return user32.LoadImageW(None, str(ICO_PATH), 1, px, px, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE


def apply_native_icon(widget) -> None:
    if sys.platform != "win32" or not ICO_PATH.exists():
        return
    try:
        import ctypes

        if "big" not in _handles:
            _handles["big"] = _load(11)     # SM_CXICON
            _handles["small"] = _load(49)   # SM_CXSMICON
        user32 = ctypes.windll.user32
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = ctypes.c_void_p(int(widget.winId()))
        WM_SETICON = 0x0080
        if _handles.get("big"):
            user32.SendMessageW(hwnd, WM_SETICON, ctypes.c_void_p(1), ctypes.c_void_p(_handles["big"]))
        if _handles.get("small"):
            user32.SendMessageW(hwnd, WM_SETICON, ctypes.c_void_p(0), ctypes.c_void_p(_handles["small"]))
    except Exception:
        pass


class NativeIconFilter(QObject):
    """Applies the native icon to every top-level window when first shown."""

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Show:
            try:
                if obj.isWidgetType() and obj.isWindow() and not obj.property("_aktivIcon"):
                    obj.setProperty("_aktivIcon", True)
                    apply_native_icon(obj)
            except Exception:
                pass
        return False

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tray_odoo_app.tray_app import build_app_stylesheet, TrayApplication, build_app_icon
    from tray_odoo_app.theme import apply_palette
    from tray_odoo_app.win_icons import NativeIconFilter
else:
    from .tray_app import build_app_stylesheet, TrayApplication, build_app_icon
    from .theme import apply_palette
    from .win_icons import NativeIconFilter


APP_USER_MODEL_ID = "AktivSoftware.InventorConnector"


def _set_windows_app_id():
    """Give the process its own taskbar identity. Without this, Windows
    groups our windows under python.exe / pythonw.exe and shows the
    Python icon on the taskbar instead of ours. Must run before the
    first window is created."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


# Also used by the installer (AppMutex in Inventor_Odoo_Tray.iss) to see
# whether the app is running before it replaces the exe.
SINGLE_INSTANCE_MUTEX = "AktivInventorConnector"


def _already_running() -> bool:
    """True when another copy of the app is already running for this user
    (e.g. started by Windows at login AND from the Start menu). Uses a
    named Windows mutex; the handle is kept open for the process lifetime."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        already = kernel32.GetLastError() == 183          # ERROR_ALREADY_EXISTS
        globals()["_INSTANCE_MUTEX_HANDLE"] = handle       # keep it alive
        return bool(handle) and already
    except Exception:
        return False


def main():
    if _already_running():
        # Point the user to the copy that is already in the tray.
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, "Inventor Connector is already running.\n\n"
                "Click the aktiv icon in the system tray (bottom-right, next to the clock) to use it.",
                "Inventor Connector", 0x40 | 0x40000)          # MB_ICONINFORMATION | MB_TOPMOST
        except Exception:
            pass
        return 0
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Inventor Connector")
    app.setWindowIcon(build_app_icon())
    # Windows: also set the native taskbar/Alt-Tab icon on every window.
    app._native_icons = NativeIconFilter(app)
    app.installEventFilter(app._native_icons)

    # Force a fixed light style/palette before applying our own QSS.
    # Without this, Windows dark mode makes Qt hand out a dark QPalette to
    # controls the stylesheet doesn't explicitly recolor (combo popups,
    # placeholder text...) - white-on-white text. See theme.apply_palette.
    apply_palette(app)

    app.setStyleSheet(build_app_stylesheet())

    if not QSystemTrayIcon.isSystemTrayAvailable():
        QMessageBox.critical(None, "Inventor Connector", "The system tray is not available on this system.")
        return 1

    tray = TrayApplication()
    tray.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

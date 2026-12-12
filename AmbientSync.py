"""
AmbientSync.py
Universal Real-Time Screen-Reactive RGB Keyboard Studio for Windows 11.

Supported CLI flags:
  --minimized         Start minimized to the system tray (Windows startup).
  --restore-lighting  Headless fast exit: restores keyboard lighting to clean static
                      color without initializing Qt or opening a window (uninstaller).
"""

from __future__ import annotations

import ctypes
import os
import sys

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

MUTEX_NAME = "AmbientSync_Running_Mutex"
IPC_SERVER_NAME = "AmbientSync_IPC_v3"
WM_AMBIENTSYNC_WAKE = 0x8000 + 0x42  # WM_APP + 0x42
ERROR_ALREADY_EXISTS = 183


def _get_hwnd_file() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "AmbientSync")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "instance.hwnd")


def _signal_existing_instance() -> None:
    """Wakes an already-running AmbientSync window from tray without launching a duplicate."""
    # 1. Fast Win32 PostMessage path using saved HWND
    try:
        hwnd_file = _get_hwnd_file()
        if os.path.exists(hwnd_file):
            with open(hwnd_file, "r", encoding="utf-8") as fh:
                hwnd = int(fh.read().strip())
            user32 = ctypes.windll.user32
            if hwnd and user32.IsWindow(ctypes.c_void_p(hwnd)):
                user32.PostMessageW(ctypes.c_void_p(hwnd), WM_AMBIENTSYNC_WAKE, 0, 0)
    except Exception:
        pass

    # 2. Reliable Qt LocalSocket IPC fallback (Windows named pipe — zero firewall prompt)
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket

        _tmp_app = QCoreApplication.instance() or QCoreApplication(sys.argv)
        sock = QLocalSocket()
        sock.connectToServer(IPC_SERVER_NAME)
        if sock.waitForConnected(400):
            sock.write(b"WAKE")
            sock.flush()
            sock.waitForBytesWritten(300)
            sock.disconnectFromServer()
    except Exception:
        pass


def _run_headless_restore() -> int:
    """Restore keyboard lighting cleanly with zero GUI or console overhead."""
    try:
        from lighting_engine import EXIT_RESTORE_RGB, UnifiedLightingController

        ctrl = UnifiedLightingController()
        if ctrl.connect():
            ctrl.write_color_sync(*EXIT_RESTORE_RGB, force=True)
            ctrl.close(restore_rgb=EXIT_RESTORE_RGB)
    except Exception:
        pass
    return 0


def main() -> None:
    if sys.platform != "win32":
        sys.exit(1)

    if "--restore-lighting" in sys.argv:
        sys.exit(_run_headless_restore())

    from logger_setup import init_watchdog_logging, install_qt_log_handler

    logger = init_watchdog_logging()

    # Single-instance mutex check — wake existing tray window instead of spawning duplicate
    _app_mutex = None
    try:
        k32 = ctypes.windll.kernel32
        k32.SetLastError(0)
        _app_mutex = k32.CreateMutexW(None, False, MUTEX_NAME)
        if k32.GetLastError() == ERROR_ALREADY_EXISTS:
            logger.info("Secondary instance detected — waking existing AmbientSync window.")
            _signal_existing_instance()
            if _app_mutex:
                k32.CloseHandle(_app_mutex)
            sys.exit(0)
    except Exception:
        pass

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AmbientSync.Studio.3")
    except Exception:
        pass

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from main_window import MainWindow
    from ui_widgets import get_asset_path

    install_qt_log_handler(logger)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("AmbientSync")
    app.setQuitOnLastWindowClosed(False)

    ico_path = get_asset_path("ambientsync.ico")
    if os.path.exists(ico_path):
        app.setWindowIcon(QIcon(ico_path))

    start_minimized = "--minimized" in sys.argv
    logger.info("Starting AmbientSync (minimized=%s, frozen=%s)", start_minimized, getattr(sys, "frozen", False))
    window = MainWindow(start_minimized=start_minimized)
    exit_code = app.exec()

    if _app_mutex:
        try:
            ctypes.windll.kernel32.CloseHandle(_app_mutex)
        except Exception:
            pass
    logger.info("AmbientSync exited cleanly (code=%s)", exit_code)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()

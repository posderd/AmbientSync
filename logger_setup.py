"""
logger_setup.py
Silent rotating watchdog logger (%LOCALAPPDATA%\AmbientSync\logs\ambientsync.log)
with global Python, background thread, and Qt exception hooks.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import threading
import traceback
from typing import Optional


_LOGGER: Optional[logging.Logger] = None


def get_logs_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "AmbientSync", "logs")
    os.makedirs(folder, exist_ok=True)
    return folder


def get_log_file_path() -> str:
    return os.path.join(get_logs_dir(), "ambientsync.log")


def init_watchdog_logging() -> logging.Logger:
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER

    logger = logging.getLogger("AmbientSync")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    try:
        log_path = get_log_file_path()
        handler = RotatingFileHandler(
            log_path,
            maxBytes=1_048_576,  # 1 MB per log file
            backupCount=3,       # keep up to 3 rotated logs
            encoding="utf-8",
            delay=True,
        )
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    except Exception:
        logger.addHandler(logging.NullHandler())

    orig_sys_hook = sys.excepthook

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("Uncaught main-thread exception:\n%s", tb_str)
        try:
            orig_sys_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _sys_excepthook

    if hasattr(threading, "excepthook"):
        orig_thr_hook = threading.excepthook

        def _thread_excepthook(args) -> None:
            tb_str = "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            )
            tname = getattr(args.thread, "name", "unknown")
            logger.error("Uncaught exception in thread '%s':\n%s", tname, tb_str)
            try:
                orig_thr_hook(args)
            except Exception:
                pass

        threading.excepthook = _thread_excepthook

    _LOGGER = logger
    return logger


def install_qt_log_handler(logger: logging.Logger) -> None:
    """Routes Qt warning/critical/fatal diagnostics into the rotating log file."""
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def _qt_handler(mode, _context, message: str) -> None:
            if mode == QtMsgType.QtFatalMsg:
                logger.critical("[QtFatal] %s", message)
            elif mode == QtMsgType.QtCriticalMsg:
                logger.error("[QtCritical] %s", message)
            elif mode == QtMsgType.QtWarningMsg:
                if "Wayland" not in message:
                    logger.warning("[QtWarning] %s", message)

        qInstallMessageHandler(_qt_handler)
    except Exception:
        pass

from __future__ import annotations

import logging
import os
import sys
import tempfile
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path


def _resolve_log_path() -> Path:
    """Pick a log file path that is writable even when running as a
    PyInstaller one-file exe (where the exe's folder may be read-only).

    Order of preference:
      1. Next to the running exe / script  (best for quick inspection)
      2. The user's home directory
      3. The temp directory
    """
    candidates: list[Path] = []

    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent)
    candidates.append(Path(__file__).resolve().parent)
    candidates.append(Path.home())
    candidates.append(Path(tempfile.gettempdir()))

    for folder in candidates:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            test_file = folder / ".cad_tray_write_test"
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink()
            return folder / "cad_tray.log"
        except Exception:
            continue
    return Path(tempfile.gettempdir()) / "cad_tray.log"


LOG_PATH = _resolve_log_path()

_logger: logging.Logger | None = None


def get_logger() -> logging.Logger:
    global _logger
    if _logger is not None:
        return _logger

    logger = logging.getLogger("cad_tray")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        # Roll the log over at midnight and keep 7 days of daily backups
        # (~1 week of history) so a tray app left running for months
        # doesn't grow one unbounded log file. Old files beyond the 7th
        # are deleted automatically by the handler.
        file_handler = TimedRotatingFileHandler(
            str(LOG_PATH),
            when="midnight",
            interval=1,
            backupCount=7,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except Exception:
        pass

    _logger = logger
    logger.info("Logger initialized. Log file: %s", LOG_PATH)
    return logger

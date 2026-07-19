"""Shared filesystem locations for the app (dev and frozen builds).

Everything user-writable lives under one per-user directory —
``%LOCALAPPDATA%/FundAnalyzer`` on Windows, ``~/.fundanalyzer`` elsewhere —
never next to the executable (Program Files is read-only for a frozen app).
Bundled read-only data resolves through PyInstaller's ``sys._MEIPASS`` when
frozen.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "FundAnalyzer"


def is_frozen() -> bool:
    """True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def app_data_dir() -> Path:
    """Writable per-user data dir (logs, cache, history DB, config)."""
    base = os.getenv("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def logs_dir() -> Path:
    """Directory for rotating log files."""
    return app_data_dir() / "logs"


def history_db_path() -> Path:
    """SQLite snapshot-history database location."""
    return app_data_dir() / "history.db"


def config_path() -> Path:
    """User configuration file location."""
    return app_data_dir() / "config.json"


def bundled_data_path(relative: str) -> Path:
    """Resolve a read-only file shipped with the app (e.g. the issuer registry).

    In a frozen build, data files live under ``sys._MEIPASS``; in dev they sit
    next to the package source.
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative
    return Path(__file__).resolve().parent.parent / relative

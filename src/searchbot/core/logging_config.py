from __future__ import annotations

import logging
import sys
from pathlib import Path

from searchbot.core.config import settings


def configure_logging() -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"

    # When running as a windowed EXE there is no visible console; log to a file
    # next to the EXE so we can debug provider failures on the boss PC.
    try:
        if getattr(sys, "frozen", False):
            base_dir = Path(sys.executable).resolve().parent
        else:
            # .../src/searchbot/core/logging_config.py -> project root
            base_dir = Path(__file__).resolve().parents[3]
        log_path = base_dir / "searchbot.log"
        handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
    except Exception:
        handlers = []

    try:
        logging.basicConfig(level=level, format=fmt, handlers=handlers if handlers else None)
    except Exception:
        logging.basicConfig(level=level, format=fmt)

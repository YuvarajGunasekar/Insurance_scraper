"""Configure timestamped console and rotating-file logging for the automation runner."""

from __future__ import annotations

__all__ = ["configure_logger", "LOGGER_NAME"]

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from config.settings import _get_int as _settings_get_int, get_env_str

LOGGER_NAME = "login_automation"

# Shared formatter — same style as the API logger, created once.
_FORMATTER = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def configure_logger(log_directory: Path) -> logging.Logger:
    """Return the automation logger, adding handlers on first call only."""
    logger = logging.getLogger(LOGGER_NAME)
    if getattr(logger, "_automation_configured", False):
        return logger

    log_directory.mkdir(parents=True, exist_ok=True)

    level_name = get_env_str("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(log_level)
    logger.propagate = False

    max_bytes = _settings_get_int("LOG_MAX_BYTES", 2_000_000, min_value=1024)
    backup_count = _settings_get_int("LOG_BACKUP_COUNT", 3, min_value=1)

    file_handler = RotatingFileHandler(
        log_directory / "automation.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(_FORMATTER)
    file_handler.setLevel(log_level)

    # Write to stdout so output appears in the CMD window alongside uvicorn.
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(_FORMATTER)
    console_handler.setLevel(log_level)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger._automation_configured = True  # type: ignore[attr-defined]
    return logger

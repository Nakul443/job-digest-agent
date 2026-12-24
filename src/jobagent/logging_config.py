"""Logging configuration for jobagent using standard library rotating file handler."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from jobagent.config import get_settings

_configured = False


def configure_logging() -> None:
    """Set up rotating file handler in LOG_DIR and console logging."""
    global _configured
    if _configured:
        return

    settings = get_settings()
    log_dir = Path(settings.LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / "jobagent.log"
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,  # 10 MB
        backupCount=5,
        encoding="utf-8",
    )
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    file_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    log_level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
    root_logger.setLevel(log_level)
    root_logger.addHandler(file_handler)

    _configured = True

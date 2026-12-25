"""Logging helpers: rotating UTF-8 file log with IMEI/ICCID redaction."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "asr1803_diag"

_ICCID_RE = re.compile(r"(?<!\d)\d{18,20}(?!\d)")
_IMEI_RE = re.compile(r"(?<!\d)\d{15}(?!\d)")


def redact(text: str) -> str:
    """Mask the middle of 15-digit IMEIs and 18-20 digit ICCIDs."""
    text = _ICCID_RE.sub(_mask, text)
    return _IMEI_RE.sub(_mask, text)


def _mask(match: re.Match[str]) -> str:
    digits = match.group(0)
    return f"{digits[:2]}{'*' * (len(digits) - 4)}{digits[-2:]}"


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(
    path: Path | str,
    level: int = logging.INFO,
    max_bytes: int = 1_000_000,
    backup_count: int = 3,
) -> logging.Logger:
    """Configure the package logger to write redacted UTF-8 logs to ``path``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(
        path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setFormatter(
        _RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logger.addHandler(handler)
    return logger

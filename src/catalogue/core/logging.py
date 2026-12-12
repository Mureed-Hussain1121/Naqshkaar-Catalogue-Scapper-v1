"""Logging with automatic secret redaction.

Use `event(logger, "message", key=value, ...)` to log structured fields. Passwords, API secrets
and credentials inside URLs are masked before anything is written.
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Any, TextIO
from urllib.parse import unquote, urlsplit

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # credentials inside URLs: scheme://user:password@host
    (re.compile(r"(://[^:/\s@]+:)([^@\s]+)(@)"), r"\1***\3"),
    # key=value / key: value pairs for sensitive keys
    (
        re.compile(
            r"(?i)\b(api[_-]?secret|api[_-]?key|password|passwd|secret|token)\b(\s*[=:]\s*)([^\s,;&]+)"
        ),
        r"\1\2***",
    ),
]
_known_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Mask this exact value wherever it appears in log output."""
    if value and len(value) >= 4:
        _known_secrets.add(value)


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    for secret in _known_secrets:
        text = text.replace(secret, "***")
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        fields = getattr(record, "fields", None)
        if fields:
            record.fields = {k: redact(v) if isinstance(v, str) else v for k, v in fields.items()}
        return True


class KeyValueFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        fields = getattr(record, "fields", None)
        if fields:
            line += " | " + " ".join(f"{k}={v}" for k, v in fields.items())
        return line


def configure_logging(level: str | int = "INFO", stream: TextIO | None = None) -> logging.Logger:
    """Configure the 'catalogue' logger (idempotent) and register known secrets."""
    from catalogue.config import get_settings

    settings = get_settings()
    register_secret(settings.cloudinary_api_secret)
    register_secret(settings.cloudinary_api_key)
    try:
        register_secret(unquote(urlsplit(settings.database_url).password or ""))
    except ValueError:
        pass

    logger = logging.getLogger("catalogue")
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(KeyValueFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    logger.addHandler(handler)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Logger under the 'catalogue' namespace, e.g. get_logger('fetcher')."""
    return logging.getLogger(f"catalogue.{name}")


def event(logger: logging.Logger, message: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, message, extra={"fields": fields})

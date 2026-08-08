"""Bounded local diagnostics for unexpected Agent failures.

Public API responses deliberately contain only stable error codes.  This module
keeps the corresponding traceback local while redacting configured credentials
and common secret-bearing fragments before a formatter writes them to disk.
"""

from __future__ import annotations

from logging.handlers import RotatingFileHandler
import json
import logging
import os
from pathlib import Path
import re
from threading import RLock
from typing import Any


_LOCK = RLock()
_CONFIGURED_ROOT: Path | None = None
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(authorization|api[_-]?key|token|secret|password)\s*([=:])\s*[^\s,;]+"
)
_BEARER_TOKEN = re.compile(r"(?i)bearer\s+[^\s,;]+")


def _secret_values() -> tuple[str, ...]:
    values: list[str] = []
    for name, value in os.environ.items():
        if not value or len(value) < 4:
            continue
        normalized = name.casefold()
        if any(marker in normalized for marker in ("key", "token", "secret", "password", "authorization")):
            values.append(value)
    return tuple(sorted(set(values), key=len, reverse=True))


def redact_text(value: object) -> str:
    """Return a log-safe string without credential values."""

    text = str(value)
    for secret in _secret_values():
        text = text.replace(secret, "[REDACTED]")
    text = _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", text)
    return _BEARER_TOKEN.sub("Bearer [REDACTED]", text)


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def configure_diagnostics(log_dir: str | Path | None = None) -> Path:
    """Configure one rotating local file handler and return its directory."""

    global _CONFIGURED_ROOT
    root = Path(log_dir or os.environ.get("PAGEINDEX_AGENT_LOG_DIR", ".local/runtime/logs")).resolve()
    with _LOCK:
        logger = logging.getLogger("pageindex_agent")
        if _CONFIGURED_ROOT == root and logger.handlers:
            return root
        root.mkdir(parents=True, exist_ok=True)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        handler = RotatingFileHandler(root / "agent.log", encoding="utf-8", maxBytes=1_000_000, backupCount=3)
        handler.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        _CONFIGURED_ROOT = root
    return root


def log_exception(component: str, message: str, error: BaseException, **context: Any) -> None:
    """Write a redacted traceback with bounded, non-payload context."""

    if _CONFIGURED_ROOT is None:
        configure_diagnostics()
    safe_context = {
        str(key): redact_text(value)
        for key, value in context.items()
        if str(key) not in {"content", "payload", "result", "response", "data_base64"}
    }
    logging.getLogger(component).error(
        "%s error_type=%s context=%s",
        message,
        type(error).__name__,
        safe_context,
        exc_info=(type(error), error, error.__traceback__),
    )


def log_terminal_submission(
    *,
    attempt_id: str,
    submission: object,
    issues: object,
    error: BaseException | None = None,
) -> None:
    """Persist bounded terminal input and validation facts for local diagnosis."""

    if _CONFIGURED_ROOT is None:
        configure_diagnostics()
    logger = logging.getLogger("pageindex_agent.terminal")
    safe_submission = redact_text(json.dumps(submission, ensure_ascii=False, default=str)[:40_000])
    safe_issues = redact_text(json.dumps(issues, ensure_ascii=False, default=str)[:20_000])
    if error is None:
        logger.info("attempt=%s terminal_submission=%s issues=%s", redact_text(attempt_id), safe_submission, safe_issues)
    else:
        logger.error(
            "attempt=%s terminal_submission=%s issues=%s",
            redact_text(attempt_id), safe_submission, safe_issues,
            exc_info=(type(error), error, error.__traceback__),
        )


__all__ = ["configure_diagnostics", "log_exception", "log_terminal_submission", "redact_text"]

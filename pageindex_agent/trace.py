"""Request correlation context shared by Agent application and transports."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator


_backend_trace: ContextVar[tuple[str, str] | None] = ContextVar(
    "pageindex_backend_trace", default=None
)


@contextmanager
def bind_backend_trace(session_id: str, turn_id: str) -> Iterator[None]:
    token = _backend_trace.set((session_id, turn_id))
    try:
        yield
    finally:
        _backend_trace.reset(token)


def current_backend_trace() -> tuple[str, str] | None:
    return _backend_trace.get()


__all__ = ["bind_backend_trace", "current_backend_trace"]

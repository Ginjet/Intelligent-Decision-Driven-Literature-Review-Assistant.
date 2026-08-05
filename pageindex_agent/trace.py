"""Request correlation context shared by Agent application and transports."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator


_backend_trace: ContextVar[tuple[str, str] | None] = ContextVar(
    "pageindex_backend_trace", default=None
)
_agent_trace: ContextVar[tuple[Any, str, str] | None] = ContextVar(
    "pageindex_agent_trace", default=None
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


@contextmanager
def bind_agent_trace(store: Any, session_id: str, turn_id: str) -> Iterator[None]:
    token = _agent_trace.set((store, session_id, turn_id))
    try:
        yield
    finally:
        _agent_trace.reset(token)


def record_agent_event(event_type: str, *, payload: dict[str, Any] | None = None) -> bool:
    bound = _agent_trace.get()
    if bound is None:
        return False
    store, session_id, turn_id = bound
    try:
        module = __import__("index_tree.observability.session_store", fromlist=["RequestTrace"])
        trace = module.RequestTrace(session_id=session_id, request_id=f"agent-{turn_id}", turn_id=turn_id)
        return bool(store.record_event(trace, event_type, payload=payload))
    except Exception:
        return False


__all__ = ["bind_agent_trace", "bind_backend_trace", "current_backend_trace", "record_agent_event"]

"""Command idempotency helpers shared by gateway mutating routes."""

from __future__ import annotations

from typing import Any, Callable

from .events import EventStore


def run_idempotent(
    store: EventStore,
    command_id: str,
    command_name: str,
    target_id: str,
    action: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    existing = store.command_result(command_id)
    if existing is not None:
        return existing
    if not store.reserve_command(command_id, command_name, target_id):
        existing = store.command_result(command_id)
        if existing is not None:
            return existing
        raise RuntimeError("command is already being processed")
    try:
        response = action()
    except Exception:
        # A failed command may be retried with the same id.  The durable fact
        # is the absence of a response, not a synthetic success payload.
        store.release_command(command_id)
        raise
    store.save_command_result(command_id, response)
    return response


__all__ = ["run_idempotent"]

"""Bridge the Python Agent history model to the React history component."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
from typing import Any

import streamlit.components.v1 as components

from pageindex_agent.domain import Message, TurnRecord


_FRONTEND_ROOT = Path(__file__).with_name("history_component_frontend")
_DIST_ROOT = _FRONTEND_ROOT / "dist"
_DIST_ENTRY = _DIST_ROOT / "index.html"
_COMPONENT_NAME = "pageindex_agent_history"
_component: Any | None = None


def is_available() -> bool:
    """Return whether the local frontend bundle has been built."""

    return _DIST_ENTRY.is_file()


def _component_function() -> Any | None:
    global _component
    if not is_available():
        return None
    if _component is None:
        _component = components.declare_component(
            _COMPONENT_NAME,
            path=str(_DIST_ROOT),
        )
    return _component


def _citation_payload(citation: Any) -> dict[str, Any]:
    return {
        "citationId": citation.citation_id,
        "documentName": citation.document_name,
        "physicalPage": citation.physical_page,
        "startLine": citation.start_line,
        "endLine": citation.end_line,
        "assetId": citation.asset_id,
        "availability": citation.availability,
    }


def _message_payload(message: Message) -> dict[str, Any]:
    return {
        "messageId": message.message_id,
        "turnId": message.turn_id,
        "role": message.role,
        "content": message.content,
        "citations": [_citation_payload(item) for item in message.citations],
    }


def _failure_payload(failure: Any | None) -> dict[str, Any] | None:
    if failure is None:
        return None
    return {
        "failureCode": failure.failure_code,
        "retryable": failure.retryable,
        "publicMessage": failure.public_message,
    }


def build_payload(
    conversation_id: str,
    turns: Sequence[TurnRecord],
    messages: Sequence[Message],
) -> dict[str, Any]:
    """Create a JSON-safe snapshot consumed by the virtualized history UI."""

    by_turn: dict[str, list[Message]] = {}
    for message in messages:
        by_turn.setdefault(message.turn_id, []).append(message)

    return {
        "conversationId": conversation_id,
        "turns": [
            {
                "turnId": turn.turn_id,
                "conversationId": turn.conversation_id,
                "turnNumber": turn.turn_number,
                "retryOfTurnId": turn.retry_of_turn_id,
                "status": turn.status,
                "outcome": turn.outcome,
                "failure": _failure_payload(turn.failure),
                "progressEvents": [
                    {"kind": event.kind, "message": event.message}
                    for event in turn.progress_events
                ],
                "messages": [
                    _message_payload(message)
                    for message in by_turn.get(turn.turn_id, [])
                ],
            }
            for turn in turns
        ],
    }


def render(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Render the component and return one-shot user events, if any."""

    component = _component_function()
    if component is None:
        return None
    value = component(
        data=dict(payload),
        default=None,
        key=f"history-{payload['conversationId']}",
    )
    return value if isinstance(value, Mapping) else None


def enabled_by_environment() -> bool:
    """Allow tests or local debugging to disable the built component."""

    return os.environ.get("PAGEINDEX_AGENT_HISTORY_COMPONENT", "on").lower() not in {
        "0",
        "false",
        "off",
    }


__all__ = ["build_payload", "enabled_by_environment", "is_available", "render"]

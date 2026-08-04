"""Compact prompts for one autonomous research decision path."""

from __future__ import annotations

import json
from typing import Any

from ..domain import TurnRequest


RESEARCH_DECISION_PROMPT = """You are the decision maker for a document research turn.
Choose exactly one action: call one or more independent research tools, answer, or
ask for clarification. Every tool call must state one short information objective.
Navigation is not evidence. Only current-turn observations support document facts.
Use history_recall only for what a listed history message already said, and cite its
history_message_ids instead of PageIndex evidence. Use natural coordinates directly
when the question identifies one document and page or line. Do not expose hidden reasoning,
paths, provider markup, or image bytes."""


FINALIZE_PROMPT = """The research budget or no-progress boundary requires convergence.
Do not call tools. Return an answer only if every document claim has current-turn
observations or the block is an explicitly supported history_recall; otherwise
return insufficient_evidence with missing aspects and limitations."""


def decision_prompt(request: TurnRequest, context: dict[str, Any], *, must_finalize: bool) -> str:
    """Project only the semantic sections the model needs for its next action."""

    projection = {
        "question": request.question,
        "recent_context": context.get("recent_context", {}),
        "scope": context.get("scope", {}),
        "research_state": context.get("research_state", {}),
        "capabilities": context.get("capabilities", {}),
        "budget": context.get("budget", {}),
        "must_finalize": must_finalize,
    }
    return json.dumps(projection, ensure_ascii=True, sort_keys=True)


def repair_prompt(operation: str, raw_output: object) -> str:
    value = repr(raw_output)
    return (
        f"Repair the invalid {operation} structured output. Return only the required "
        f"JSON object and preserve the action contract. Invalid output: {value[:4000]}"
    )


__all__ = ["FINALIZE_PROMPT", "RESEARCH_DECISION_PROMPT", "decision_prompt", "repair_prompt"]

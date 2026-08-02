"""Single-path prompts for planning and evidence-bounded decisions."""

from __future__ import annotations

from ..domain import TurnRequest


def planning_prompt(request: TurnRequest) -> str:
    recent = "\n".join(f"User: {turn.user_content}\nAssistant: {turn.assistant_content}" for turn in request.recent_turns)
    return (
        "Plan one evidence research turn. Resolve short references using recent completed turns, "
        "but never treat history as evidence. Return a QueryPlan or a clarification question.\n"
        f"Question: {request.question}\nRecent turns:\n{recent or '(none)'}\n"
        "Required aspects must be concrete and the standalone query must be searchable."
    )


def decision_prompt(request: TurnRequest, context: dict[str, object], *, must_finalize: bool) -> str:
    return (
        "Decide the next research action. Search results and descriptors are navigation only. "
        "Only observations are evidence. Every answered block must cite observation IDs. "
        f"must_finalize={must_finalize}\nQuestion: {request.question}\nContext: {context}"
    )


def repair_prompt(operation: str, raw_output: object) -> str:
    return f"Repair invalid structured output for {operation}. Return only the required JSON object. Raw value: {raw_output!r}"


__all__ = ["decision_prompt", "planning_prompt", "repair_prompt"]

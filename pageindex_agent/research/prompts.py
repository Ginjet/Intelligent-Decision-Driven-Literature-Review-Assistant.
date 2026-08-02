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
    plan = context.get("plan")
    visual_instruction = ""
    if isinstance(plan, dict) and plan.get("visual_intent") is True:
        observations = context.get("observations")
        has_visual_observation = any(
            isinstance(item, dict)
            and item.get("source_kind") in {"rendered_page", "asset"}
            for item in observations or []
        )
        if has_visual_observation:
            visual_instruction = (
                " Visual evidence has already been read. Use its observation ID(s) "
                "as evidence and answer the visual question when the page supports "
                "the claim; do not return insufficient_evidence merely because no "
                "additional text observation is present."
            )
        else:
            visual_instruction = (
                " The plan requires visual evidence. Before answering or declaring "
                "insufficient evidence, use explore_page_window and then view_pages "
                "or view_assets when applicable; only finalize after those visual "
                "tools have been attempted or report their explicit error."
            )
    return (
        "Decide the next research action. Search results and descriptors are navigation only. "
        "Only observations are evidence. Every answered block must cite observation IDs. "
        f"{visual_instruction} "
        f"must_finalize={must_finalize}\nQuestion: {request.question}\nContext: {context}"
    )


def repair_prompt(operation: str, raw_output: object) -> str:
    return f"Repair invalid structured output for {operation}. Return only the required JSON object. Raw value: {raw_output!r}"


__all__ = ["decision_prompt", "planning_prompt", "repair_prompt"]

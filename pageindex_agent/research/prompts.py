"""Compact prompts for one autonomous research decision path."""

from __future__ import annotations

import json
from typing import Any

from ..domain import TurnRequest


RESEARCH_DECISION_PROMPT = """You are the decision maker for a document research turn.
Choose exactly one action: call one or more independent research tools, answer, or
ask for clarification. Every tool call must state one short information objective.
Navigation is not evidence. Only current-turn observations support document facts.
For a general question without an explicit page or line, begin with `search` or
`inspect` on the scoped document. A document-target `inspect` uses its exact `doc_id`
with `node_id` omitted or null; it does not guess a node ID. Never invent a node ID,
page number, line range, revision, or opaque handle. Use only coordinates stated in
the question or returned by a completed tool call. Use only the handles returned by
the latest completed decision. `inspect` consumes a candidate and returns a readable
node handle; use that new node handle for the next read. A page handle can be read as
parsed PDF text or viewed visually, while an asset handle is only for visual asset
reading. Natural coordinates are revision-checked.
Every locator tool call must use exactly one locator form: handles, a node_id, a
physical_page, or a complete start_line plus end_line pair. Do not combine node_id
with page or line coordinates, and do not send an empty handles list as a locator.
The code-derived effect distinguishes navigation from evidence; do not claim progress
that is not present in the returned effect. When continuation is returned, call the
same read tool with its handle and stop only after the reported coverage is sufficient.
When a tool returns an error, follow its error code and change the locator or tool;
never repeat the same invalid call. If no evidence was obtained, do not answer a
document fact.
Use history_recall only for what a listed history message already said, and cite its
history_message_ids instead of PageIndex evidence. Use natural coordinates directly
when the question identifies one document and page or line. Do not expose hidden reasoning,
paths, provider markup, or image bytes."""


RESEARCH_FUNCTION_PROMPT = """You are the research agent for one frozen document scope.
Use native function calls for every action. Research calls are navigation unless they
create text observations; visual sources require record_visual_findings before they
can support a document claim. Keep calls independent within one response, cite only
current-turn evidence or public history message IDs, and never invent handles,
revisions, pages, lines, or facts. Use submit_answer or request_clarification as the
only terminal action. A checklist describes answer coverage only: it must not contain
queries, tools, execution order, handles, or proposed answers. If evidence is missing,
state what is missing instead of claiming the document did not disclose it."""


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


__all__ = ["FINALIZE_PROMPT", "RESEARCH_DECISION_PROMPT", "RESEARCH_FUNCTION_PROMPT", "decision_prompt", "repair_prompt"]

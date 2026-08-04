"""Compact prompts for query preparation and evidence research."""

from __future__ import annotations

import json
from collections.abc import Mapping

from ..domain import TurnRequest


QUERY_PLANNER_PROMPT = """Prepare a document-research query. Resolve references from
the supplied recent turns, preserve exact names, identifiers, numbers, dates,
negation, and quoted phrases, and identify visual intent and the required answer
aspects. Return the required aspects explicitly. The selected documents are already
available. Clarify only genuine ambiguity in the user's question. Return only the
required structured result."""


RESEARCH_DECISION_PROMPT = """Research the selected documents to answer the question.
Navigation results help choose what to read but are not evidence. Use tools while
required aspects lack evidence. Answer only from registered observations and cite
their observation IDs in each answer block. Report insufficient evidence instead
of filling gaps. Never expose hidden reasoning or provider-specific citation
markup; return only a native tool call or the required structured final answer."""


FINALIZE_PROMPT = """Finalization is required. Do not call tools. Answer only when
registered observations cover every required aspect; otherwise report insufficient
evidence with explicit missing aspects and limitations."""


def planning_prompt(request: TurnRequest) -> str:
    recent = "\n".join(
        f"User: {turn.user_content}\nAssistant: {turn.assistant_content}"
        for turn in request.recent_turns
    )
    documents = "\n".join(
        "- "
        f"{document.doc_name} (doc_id={document.doc_id}, "
        f"type={document.document_type}, "
        f"pages={document.page_count if document.page_count is not None else 'unknown'}, "
        f"lines={document.line_count if document.line_count is not None else 'unknown'})"
        for document in request.documents
    )
    return (
        f"Question: {request.question}\n"
        "Selected documents (already available through PageIndex):\n"
        f"{documents or '(metadata unavailable; use the selected scope and research tools)'}\n"
        f"Recent completed turns (context only, not evidence):\n{recent or '(none)'}\n"
        "Return the QueryPlan or clarification object only."
    )


def _visual_capability(context: Mapping[str, object]) -> str:
    capabilities = context.get("capabilities")
    enabled = isinstance(capabilities, Mapping) and capabilities.get(
        "vision_enabled"
    ) is True
    if enabled:
        return (
            "vision=true. Visual tools are available; only viewed pages or assets "
            "become visual observations."
        )
    return (
        "vision=false. Visual tools are unavailable; report insufficient evidence "
        "when text cannot support a required visual claim."
    )


def decision_prompt(
    request: TurnRequest,
    context: dict[str, object],
    *,
    must_finalize: bool,
) -> str:
    visual_state = _visual_capability(context)
    context_json = json.dumps(context, ensure_ascii=True, sort_keys=True)
    return (
        f"Question: {request.question}\n"
        f"must_finalize={str(must_finalize).lower()}; {visual_state}\n"
        f"Research state: {context_json}"
    )


def repair_prompt(operation: str, raw_output: object) -> str:
    return (
        f"Repair invalid structured output for {operation}. Return only the required "
        f"JSON object; do not explain the repair or reveal hidden reasoning. "
        f"Raw value: {raw_output!r}"
    )


__all__ = [
    "FINALIZE_PROMPT",
    "QUERY_PLANNER_PROMPT",
    "RESEARCH_DECISION_PROMPT",
    "decision_prompt",
    "planning_prompt",
    "repair_prompt",
]

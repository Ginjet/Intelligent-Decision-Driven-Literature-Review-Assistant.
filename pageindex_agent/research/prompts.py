"""Shared prompts for planning, evidence research, and finalization."""

from __future__ import annotations

import json
from collections.abc import Mapping

from ..domain import TurnRequest


QUERY_PLANNER_PROMPT = """You are the query-planning operation of an evidence-bounded research Agent.

Preserve the user's exact names, identifiers, numbers, dates, negation, and quoted
phrases. Extract concrete required_aspects, optional subqueries, preserved_terms,
lexical_sensitive, and visual_intent. Keep the standalone_query searchable and
faithful to the question. Do not search, invent evidence, or include search results
in the plan. The selected documents are already available through the research
tools. Never ask the user for a document link, title, or pasted body. Ask for
clarification only when the user's question itself is ambiguous. Never reveal
hidden reasoning; return only the requested structured result.
"""


RESEARCH_DECISION_PROMPT = """You are the research-decision operation of an evidence-bounded Agent.

Complete this loop one action at a time:
understand the required aspects -> search navigation candidates -> optionally use
tree/node navigation -> read concrete evidence -> assess coverage, gaps, and
conflicts -> answer only when the observations support every required aspect.

Search hits, descriptors, tree responses, root nodes, node guides, captions, visual
summaries, and asset locators are navigation only and cannot be cited. Only
successful lines, parsed pages, rendered pages, or extracted asset observations
can support an answer. Reuse registered refs and observations. Do not repeat an
identical query, candidate window, or evidence read. Batch independent reads, but
do not guess at actions that depend on an unread result. Every answered block must
cite observation IDs. If evidence is insufficient, return insufficient_evidence;
never fill a gap with an unsupported claim. For page-location questions such as
"which page", figure-number, or framework-diagram location requests, treat the
first rendered page as a candidate rather than confirmation. Continue checking
unexamined candidate or adjacent PageRefs, and answer the location only after a
visual observation identifies the requested figure; if candidates are exhausted,
return insufficient_evidence. Put every supporting observation ID in the
answer block's evidence_ids field. Do not emit provider-specific inline citation
markup such as private Unicode cite tags. Do not reveal hidden reasoning.
Always return final_answer and clarification objects. Set present=false and use
empty values when one is not applicable. Encode each tool_calls.arguments value
as a JSON object string.
"""


EVIDENCE_ASSESSMENT_PROMPT = """Treat every research action as an evidence assessment.

For each observation, identify covered_aspects, missing_aspects, and conflicts.
A navigation result alone covers no factual aspect. A visual observation is usable
only after the image was actually returned and attached in this turn. Keep scope
and document revisions unchanged.
"""


FINALIZE_PROMPT = """Finalize only from observations already accepted in this turn.

Bind every factual claim to one or more valid observation IDs. Do not cite search hits,
descriptors, tree navigation, captions, summaries, or unviewed images. If
the observations do not cover all required aspects, return insufficient_evidence
with explicit missing aspects and limitations. Do not call tools or add facts while
finalizing. Return final_answer with present=true and clarification with
present=false. Never reveal hidden reasoning; return only the required structured
result.
"""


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
        f"{QUERY_PLANNER_PROMPT}\n"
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
            "vision=true: visual tools are available. If the question depends on a "
            "figure, chart, image, or layout, first obtain a related PageRef or "
            "AssetRef, then use view_pages or view_assets. Only the returned visual "
            "observation can be cited. For page-location questions, one rendered "
            "page is only a candidate; compare unexamined candidate or adjacent "
            "PageRefs before confirming the location."
        )
    return (
        "vision=false: visual tools are unavailable and must not be called. Read "
        "available text evidence; if a visual claim cannot be supported without "
        "an image, return insufficient_evidence."
    )


def decision_prompt(
    request: TurnRequest,
    context: dict[str, object],
    *,
    must_finalize: bool,
) -> str:
    plan = context.get("plan")
    plan_visual = isinstance(plan, Mapping) and plan.get("visual_intent") is True
    observations = context.get("observations")
    has_visual_observation = any(
        isinstance(item, Mapping)
        and item.get("source_kind") in {"rendered_page", "asset"}
        for item in observations or []
    )
    visual_state = _visual_capability(context)
    if plan_visual and not has_visual_observation and not must_finalize:
        visual_state += (
            " The plan requires visual evidence. Before answering or declaring "
            "insufficient evidence, use explore_page_window and then view_pages or "
            "view_assets when vision=true; when vision=false, explicitly report "
            "the disabled capability and do not call those tools."
        )
    if has_visual_observation:
        visual_state += (
            " Visual evidence has already been read; use its observation ID when "
            "it supports the requested claim."
        )
    phase = FINALIZE_PROMPT if must_finalize else RESEARCH_DECISION_PROMPT
    context_json = json.dumps(context, ensure_ascii=True, sort_keys=True)
    return (
        f"{phase}\n{EVIDENCE_ASSESSMENT_PROMPT}\n{visual_state}\n"
        f"must_finalize={must_finalize}\nQuestion: {request.question}\n"
        f"Research context (navigation and observations only): {context_json}\n"
        "Return only the required structured decision."
    )


def repair_prompt(operation: str, raw_output: object) -> str:
    return (
        f"Repair invalid structured output for {operation}. Return only the required "
        f"JSON object; do not explain the repair or reveal hidden reasoning. "
        f"Raw value: {raw_output!r}"
    )


__all__ = [
    "EVIDENCE_ASSESSMENT_PROMPT",
    "FINALIZE_PROMPT",
    "QUERY_PLANNER_PROMPT",
    "RESEARCH_DECISION_PROMPT",
    "decision_prompt",
    "planning_prompt",
    "repair_prompt",
]

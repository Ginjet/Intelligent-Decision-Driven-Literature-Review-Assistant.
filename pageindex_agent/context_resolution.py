"""Resolve one user message into an explicit, scope-safe conversation focus."""

from __future__ import annotations

import json
from pathlib import PurePath
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .domain import (
    ContextAmbiguity,
    DocumentSummary,
    RecentTurn,
    ResolvedTurnContext,
)


CONTEXT_RESOLUTION_PROMPT = """You resolve conversational references before document research.
Return one strict JSON object and do not perform research. The allowed document scope is a
permission boundary, not the current semantic focus. Resolve corrections and elliptical
follow-ups such as "I mean...", "我说的是...", "that table", and "the previous question"
against the most recent compatible resolved turn. Prefer that turn's active_document_ids;
never broaden a singular correction to every allowed document. Explicit document mentions
override inherited focus. If two or more candidates are equally plausible, return an
ambiguity with a concise clarification question instead of guessing. Keep active_topic and
resolved_question in the user's language. Use only supplied document and turn IDs."""


CONTEXT_RESOLUTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "dialogue_act": {
            "type": "string",
            "enum": ["new_topic", "follow_up", "correction"],
        },
        "resolved_question": {"type": "string", "minLength": 1},
        "active_document_ids": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "uniqueItems": True,
        },
        "active_topic": {"type": "string", "minLength": 1},
        "antecedent_turn_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
        },
        "replaced_topic": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "ambiguity": {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "minLength": 1},
                        "candidate_document_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "uniqueItems": True,
                        },
                        "clarification_question": {
                            "type": "string",
                            "minLength": 1,
                        },
                    },
                    "required": [
                        "reason",
                        "candidate_document_ids",
                        "clarification_question",
                    ],
                    "additionalProperties": False,
                },
                {"type": "null"},
            ],
        },
    },
    "required": [
        "dialogue_act",
        "resolved_question",
        "active_document_ids",
        "active_topic",
        "antecedent_turn_id",
        "replaced_topic",
        "confidence",
        "ambiguity",
    ],
    "additionalProperties": False,
}


_CORRECTION_PREFIXES = (
    "我说的是",
    "我的意思是",
    "我是指",
    "更正",
    "不是这个",
    "不是这个意思",
    "i mean",
    "i meant",
    "to clarify",
    "correction",
)
_FOLLOW_UP_MARKERS = (
    "这篇",
    "该文",
    "该论文",
    "这个",
    "上述",
    "上一个",
    "上一轮",
    "前面",
    "继续",
    "它",
    "其中",
    "呢",
    "this paper",
    "that paper",
    "that table",
    "that figure",
    "the previous",
    "continue",
    "what about",
)
_ACRONYM_STOP_WORDS = frozenset({"a", "an", "and", "for", "in", "of", "on", "paper", "pdf", "the", "to"})


def _casefold(value: str) -> str:
    return value.strip().casefold()


def _starts_with_any(question: str, values: Sequence[str]) -> bool:
    folded = _casefold(question)
    return any(folded.startswith(value.casefold()) for value in values)


def _contains_any(question: str, values: Sequence[str]) -> bool:
    folded = _casefold(question)
    return any(value.casefold() in folded for value in values)


def _document_aliases(document: DocumentSummary) -> set[str]:
    sources = [document.doc_id, document.doc_name, document.doc_description]
    stem = PurePath(document.doc_name).stem
    sources.append(stem)
    aliases: set[str] = set()
    for source in sources:
        normalized = re.sub(r"[_\-.]+", " ", source).strip()
        title_text = re.sub(r"^P?\d+\s+", "", normalized, flags=re.IGNORECASE)
        if len(normalized) >= 2:
            aliases.add(normalized)
        for token in re.findall(r"[A-Z][A-Z0-9]{1,}", source):
            if not re.fullmatch(r"P?\d+", token, flags=re.IGNORECASE):
                aliases.add(token)
        words = [
            word
            for word in re.findall(r"[A-Za-z]+", title_text)
            if word.casefold() not in _ACRONYM_STOP_WORDS
        ]
        if len(words) >= 2:
            acronym = "".join(word[0] for word in words)
            if len(acronym) >= 2:
                aliases.add(acronym)
    return aliases


def explicitly_mentioned_document_ids(
    question: str,
    documents: Sequence[DocumentSummary],
) -> list[str]:
    folded = question.casefold()
    matches: list[str] = []
    for document in documents:
        for alias in sorted(_document_aliases(document), key=len, reverse=True):
            candidate = alias.casefold()
            if re.fullmatch(r"[a-z0-9]+", candidate):
                found = re.search(
                    rf"(?<![a-z0-9]){re.escape(candidate)}(?![a-z0-9])",
                    folded,
                )
            else:
                found = candidate in folded
            if found:
                matches.append(document.doc_id)
                break
    return matches


def _topic(question: str, dialogue_act: str) -> str:
    value = question.strip()
    if dialogue_act == "correction":
        folded = value.casefold()
        for prefix in _CORRECTION_PREFIXES:
            if folded.startswith(prefix.casefold()):
                value = value[len(prefix) :].strip(" \t\r\n:：,，.。!?！？")
                break
    return value or question.strip()


def _document_label(document: DocumentSummary) -> str:
    return PurePath(document.doc_name).stem or document.doc_name


def _clarification_question(documents: Sequence[DocumentSummary]) -> str:
    labels = "、".join(_document_label(item) for item in documents)
    return f"你指的是哪一篇文档：{labels}？"


def fallback_resolve_context(
    question: str,
    documents: Sequence[DocumentSummary],
    history: Sequence[RecentTurn],
) -> ResolvedTurnContext:
    """Resolve high-confidence references without making the research turn fragile."""

    scope_ids = [item.doc_id for item in documents]
    if not scope_ids:
        raise ValueError("context resolution requires at least one document")
    explicit_ids = explicitly_mentioned_document_ids(question, documents)
    previous = history[-1] if history else None
    previous_context = previous.resolved_context if previous is not None else None
    previous_ids = list(previous_context.active_document_ids) if previous_context else []
    correction = _starts_with_any(question, _CORRECTION_PREFIXES)
    follow_up = not correction and _contains_any(question, _FOLLOW_UP_MARKERS)
    dialogue_act = "correction" if correction else "follow_up" if follow_up else "new_topic"

    if explicit_ids:
        active_ids = explicit_ids
        confidence = 1.0
    elif dialogue_act in {"correction", "follow_up"} and previous_ids:
        active_ids = previous_ids
        confidence = 0.98 if correction else 0.92
    elif len(scope_ids) == 1:
        active_ids = scope_ids
        confidence = 1.0
    else:
        active_ids = scope_ids
        confidence = 0.65

    ambiguity = None
    inherited_many = (
        dialogue_act in {"correction", "follow_up"}
        and not explicit_ids
        and len(active_ids) > 1
    )
    if inherited_many:
        candidates = [item for item in documents if item.doc_id in active_ids]
        ambiguity = ContextAmbiguity(
            reason="The elliptical reference has multiple equally active documents.",
            candidate_document_ids=active_ids,
            clarification_question=_clarification_question(candidates),
        )
        confidence = min(confidence, 0.4)

    active_topic = _topic(question, dialogue_act)
    if dialogue_act == "new_topic" and active_ids == scope_ids:
        resolved_question = question.strip()
    else:
        labels = [
            _document_label(item)
            for item in documents
            if item.doc_id in active_ids
        ]
        resolved_question = f"{'、'.join(labels)}：{active_topic}"
    antecedent_turn_id = (
        previous.turn_id
        if previous is not None and dialogue_act in {"correction", "follow_up"}
        else None
    )
    return ResolvedTurnContext(
        dialogue_act=dialogue_act,
        resolved_question=resolved_question,
        active_document_ids=active_ids,
        active_topic=active_topic,
        antecedent_turn_id=antecedent_turn_id,
        replaced_topic=(
            previous_context.active_topic
            if correction and previous_context is not None
            else None
        ),
        confidence=confidence,
        ambiguity=ambiguity,
    )


def validate_resolved_context(
    value: ResolvedTurnContext | Mapping[str, Any],
    *,
    question: str,
    documents: Sequence[DocumentSummary],
    history: Sequence[RecentTurn],
    fallback: ResolvedTurnContext | None = None,
) -> ResolvedTurnContext:
    """Validate model output against frozen IDs and deterministic invariants."""

    resolved = (
        value
        if isinstance(value, ResolvedTurnContext)
        else ResolvedTurnContext.model_validate(value)
    )
    scope_ids = [item.doc_id for item in documents]
    scope = set(scope_ids)
    active_ids = resolved.active_document_ids
    if not active_ids or any(item not in scope for item in active_ids):
        raise ValueError("resolved context contains an out-of-scope document")
    history_ids = {item.turn_id for item in history}
    if (
        resolved.antecedent_turn_id is not None
        and resolved.antecedent_turn_id not in history_ids
    ):
        raise ValueError("resolved context references an unknown antecedent turn")
    if resolved.ambiguity is not None:
        candidates = resolved.ambiguity.candidate_document_ids
        if any(item not in scope for item in candidates):
            raise ValueError("context ambiguity contains an out-of-scope document")

    expected = fallback or fallback_resolve_context(question, documents, history)
    explicit_ids = explicitly_mentioned_document_ids(question, documents)
    if explicit_ids and active_ids != explicit_ids:
        raise ValueError("resolved context ignored an explicit document mention")
    if (
        expected.dialogue_act in {"correction", "follow_up"}
        and expected.ambiguity is None
        and len(expected.active_document_ids) == 1
        and active_ids != expected.active_document_ids
    ):
        raise ValueError("resolved context broadened a singular inherited focus")
    return resolved


def context_resolution_payload(
    question: str,
    documents: Sequence[DocumentSummary],
    history: Sequence[RecentTurn],
) -> str:
    turns: list[dict[str, Any]] = []
    for turn in history:
        turns.append(
            {
                "turn_id": turn.turn_id,
                "user_message_id": turn.user_message_id,
                "assistant_message_id": turn.assistant_message_id,
                "user": turn.user_content,
                "resolved_context": (
                    turn.resolved_context.model_dump(mode="json")
                    if turn.resolved_context is not None
                    else None
                ),
                "assistant": turn.assistant_content,
            }
        )
    payload = {
        "allowed_scope": {
            "documents": [
                {
                    "doc_id": item.doc_id,
                    "doc_name": item.doc_name,
                    "doc_description": item.doc_description,
                    "document_revision": item.document_revision,
                }
                for item in documents
            ]
        },
        "conversation_history": turns,
        "current_turn": {"raw_question": question},
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "CONTEXT_RESOLUTION_PROMPT",
    "CONTEXT_RESOLUTION_SCHEMA",
    "context_resolution_payload",
    "explicitly_mentioned_document_ids",
    "fallback_resolve_context",
    "validate_resolved_context",
]

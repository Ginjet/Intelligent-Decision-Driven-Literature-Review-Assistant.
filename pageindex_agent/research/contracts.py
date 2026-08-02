"""Strict contracts exchanged with the model adapter."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class QueryPlan(StrictModel):
    standalone_query: str = Field(min_length=1)
    required_aspects: list[str] = Field(min_length=1)
    preserved_terms: list[str] = Field(default_factory=list)
    subqueries: list[str] = Field(default_factory=list)
    lexical_sensitive: bool = False
    visual_intent: bool = False


class Clarification(StrictModel):
    question: str = Field(min_length=1)


class ToolCall(StrictModel):
    call_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, object] = Field(default_factory=dict)


class AnswerBlock(StrictModel):
    text: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)
    claim_type: Literal["direct", "inference"] = "direct"


class FinalAnswer(StrictModel):
    status: Literal["answered", "insufficient_evidence"]
    answer_blocks: list[AnswerBlock] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    covered_aspects: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)
    unresolved_conflicts: list[str] = Field(default_factory=list)


class Decision(StrictModel):
    action: Literal["tool", "answer", "clarify"]
    tool_calls: list[ToolCall] = Field(default_factory=list)
    final_answer: FinalAnswer | None = None
    clarification: Clarification | None = None


__all__ = [
    "AnswerBlock",
    "Clarification",
    "Decision",
    "FinalAnswer",
    "QueryPlan",
    "StrictModel",
    "ToolCall",
]

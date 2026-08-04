"""Strict contracts exchanged with the model adapter and research tools."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Objective(StrictModel):
    value: str = Field(min_length=1, max_length=240)


class Handle(StrictModel):
    handle: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=40)
    ref: dict[str, Any] = Field(default_factory=dict)
    objective: str = Field(min_length=1, max_length=240)
    remaining_uses: int = Field(default=1, ge=1)


class Budget(StrictModel):
    tool_calls_remaining: int = Field(ge=0)
    vision_calls_remaining: int = Field(ge=0)
    no_progress_streak: int = Field(ge=0)
    max_no_progress: int = Field(ge=1)
    stop_reason: str | None = None


class Clarification(StrictModel):
    question: str = Field(min_length=1, max_length=1000)


class ToolCall(StrictModel):
    call_id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_objective(self) -> ToolCall:
        objective = self.arguments.get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("every tool call requires a non-empty objective")
        if len(objective.strip()) > 240:
            raise ValueError("tool objective is too long")
        return self


class AnswerBlock(StrictModel):
    text: str = Field(min_length=1, max_length=12000)
    evidence_ids: list[str] = Field(default_factory=list)
    history_message_ids: list[str] = Field(default_factory=list)
    claim_type: Literal["direct", "inference", "history_recall"] = "direct"

    @model_validator(mode="after")
    def validate_support(self) -> AnswerBlock:
        if self.claim_type in {"direct", "inference"}:
            if not self.evidence_ids or self.history_message_ids:
                raise ValueError(
                    "document claims require evidence_ids and no history_message_ids"
                )
        elif self.evidence_ids or not self.history_message_ids:
            raise ValueError(
                "history_recall claims require history_message_ids and no evidence_ids"
            )
        return self


class FinalAnswer(StrictModel):
    status: Literal["answered", "insufficient_evidence"]
    answer_blocks: list[AnswerBlock] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_status(self) -> FinalAnswer:
        if self.status == "answered" and not self.answer_blocks:
            raise ValueError("an answered result requires answer blocks")
        return self


class Decision(StrictModel):
    action: Literal["tool", "answer", "clarify"]
    tool_calls: list[ToolCall] = Field(default_factory=list)
    final_answer: FinalAnswer | None = None
    clarification: Clarification | None = None

    @model_validator(mode="after")
    def validate_action_fields(self) -> Decision:
        if self.action == "tool":
            if not self.tool_calls or self.final_answer is not None or self.clarification is not None:
                raise ValueError("tool decisions require only non-empty tool_calls")
        elif self.action == "answer":
            if self.tool_calls or self.final_answer is None or self.clarification is not None:
                raise ValueError("answer decisions require only final_answer")
        elif self.tool_calls or self.final_answer is not None or self.clarification is None:
            raise ValueError("clarify decisions require only clarification")
        return self


class ToolResult(StrictModel):
    """The only result shape exposed to the model after a research action."""

    objective: str = Field(min_length=1, max_length=240)
    status: Literal["progress", "no_match", "blocked", "error"]
    handles: list[dict[str, Any]] = Field(default_factory=list)
    observations: list[dict[str, Any]] = Field(default_factory=list)
    navigation: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    error: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_error(self) -> ToolResult:
        if self.status in {"blocked", "error"} and self.error is None:
            raise ValueError("blocked and error results require an error")
        if self.status in {"progress", "no_match"} and self.error is not None:
            raise ValueError("successful results cannot contain an error")
        return self


def as_tool_result(value: Mapping[str, Any]) -> ToolResult:
    """Validate an adapter-produced result before it reaches the model."""

    return ToolResult.model_validate(dict(value))


__all__ = [
    "AnswerBlock",
    "Budget",
    "Clarification",
    "Decision",
    "FinalAnswer",
    "Handle",
    "Objective",
    "StrictModel",
    "ToolCall",
    "ToolResult",
    "as_tool_result",
]

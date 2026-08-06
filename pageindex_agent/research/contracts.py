"""Strict contracts exchanged with the model adapter and research tools."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import AliasChoices

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResearchToolArguments(StrictModel):
    objective: str = Field(min_length=1, max_length=240)
    research_item_ids: list[str] = Field(default_factory=list, max_length=256)


class SearchArguments(ResearchToolArguments):
    query: str = Field(min_length=1, max_length=1000)


class ContinueResultArguments(ResearchToolArguments):
    continuation_id: str = Field(min_length=1, max_length=160)


class InspectArguments(ResearchToolArguments):
    handles: list[str] = Field(default_factory=list, max_length=3)


class ReadTextArguments(ResearchToolArguments):
    handles: list[str] = Field(default_factory=list, max_length=3)


class LocatePageArguments(ResearchToolArguments):
    handles: list[str] = Field(default_factory=list, max_length=3)


class ViewPageArguments(ResearchToolArguments):
    handles: list[str] = Field(default_factory=list, max_length=3)


class ViewAssetArguments(ResearchToolArguments):
    handles: list[str] = Field(default_factory=list, max_length=3)


class ResearchItemDisposition(StrictModel):
    """Closure record for either a user constraint or a research item.

    ``research_item_id`` remains the wire name for compatibility with existing
    callers.  ``item_id`` is accepted as an input alias because the ledger is
    intentionally neutral about item kind.
    """

    research_item_id: str = Field(
        min_length=1,
        max_length=120,
        validation_alias=AliasChoices("research_item_id", "item_id"),
    )
    disposition: Literal["supported", "conflicted", "insufficient", "blocked"]
    completion_basis: str = Field(min_length=1, max_length=1000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=64)
    missing: str = Field(default="", max_length=1000)

    @property
    def item_id(self) -> str:
        return self.research_item_id

    @model_validator(mode="after")
    def validate_evidence(self) -> "ResearchItemDisposition":
        if self.disposition in {"insufficient", "blocked"} and not self.missing.strip():
            raise ValueError("insufficient and blocked items require missing")
        return self


class LedgerItemInput(StrictModel):
    """Model-facing ledger item input.

    Lifecycle and closure fields are accepted so a model can repair a ledger
    in one response, but the state registry remains the authority for them.
    """

    item_id: str = Field(min_length=1, max_length=120)
    kind: Literal["user_constraint", "research_item"]
    requirement: str = Field(min_length=1, max_length=1000)
    source_text: str | None = Field(max_length=4000)
    normalized_requirement: str | None = Field(max_length=1000)
    research_question: str | None = Field(max_length=1000)
    evidence_requirement: str | None = Field(max_length=1000)
    lifecycle: Literal["pending", "in_progress", "terminal"]
    disposition: Literal["supported", "conflicted", "insufficient", "blocked"] | None
    evidence_ids: list[str] = Field(max_length=64)
    missing: str = Field(max_length=1000)
    completion_basis: str = Field(max_length=1000)

    @model_validator(mode="after")
    def validate_kind(self) -> "LedgerItemInput":
        if self.kind == "user_constraint":
            if not self.source_text or not self.normalized_requirement:
                raise ValueError("user constraints require source_text and normalized_requirement")
        elif not self.research_question or not self.evidence_requirement:
            raise ValueError("research items require research_question and evidence_requirement")
        if self.lifecycle == "terminal" and (self.disposition is None or not self.completion_basis.strip()):
            raise ValueError("terminal ledger items require disposition and completion_basis")
        if self.disposition in {"insufficient", "blocked"} and not self.missing.strip():
            raise ValueError("insufficient and blocked items require missing")
        return self


class LedgerRevisionEvent(StrictModel):
    event_id: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)
    operation: Literal["create", "add", "revise", "split", "merge", "replace"]
    affected_item_ids: list[str] = Field(default_factory=list, max_length=256)
    replacement_item_ids: list[str] = Field(default_factory=list, max_length=256)
    note: str = Field(min_length=1, max_length=1000)


class ResearchLedger(StrictModel):
    ledger_id: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)
    items: list[LedgerItemInput] = Field(min_length=1, max_length=256)
    revision_events: list[LedgerRevisionEvent] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "ResearchLedger":
        ids = [item.item_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("ledger item IDs must be unique")
        event_ids = [event.event_id for event in self.revision_events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("ledger revision event IDs must be unique")
        return self


class ManageResearchLedgerArguments(StrictModel):
    objective: str = Field(min_length=1, max_length=240)
    action: Literal["create", "revise"]
    items: list[LedgerItemInput] = Field(min_length=1, max_length=256)
    audit_events: list[LedgerRevisionEvent] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> "ManageResearchLedgerArguments":
        item_ids = [item.item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("ledger item IDs must be unique")
        event_ids = [event.event_id for event in self.audit_events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("ledger audit event IDs must be unique")
        return self


# Kept as an import-level compatibility alias.  The old checklist contract is
# no longer emitted by the tool catalog or used for finalization.
ManageResearchChecklistArguments = ManageResearchLedgerArguments
LedgerItem = LedgerItemInput
ItemDisposition = ResearchItemDisposition


class VisualFinding(StrictModel):
    finding_type: Literal["transcription", "description", "inference"]
    text: str = Field(min_length=1, max_length=12000)
    location_hint: str = Field(default="", max_length=500)


class RecordVisualFindingsArguments(ResearchToolArguments):
    source_observation_id: str = Field(min_length=1, max_length=120)
    findings: list[VisualFinding] = Field(min_length=1, max_length=32)


class SubmitAnswerArguments(StrictModel):
    research_status: Literal["complete", "partial", "insufficient"]
    answer_blocks: list["AnswerBlock"] = Field(max_length=32)
    research_item_dispositions: list[ResearchItemDisposition] = Field(max_length=256)
    limitations: list[str] = Field(max_length=32)
    missing_aspects: list[str] = Field(max_length=32)

    @model_validator(mode="after")
    def validate_completion(self) -> "SubmitAnswerArguments":
        if self.research_status in {"complete", "partial"} and not self.answer_blocks:
            raise ValueError("complete or partial answers require answer_blocks")
        if self.research_status == "partial" and not self.missing_aspects:
            raise ValueError("partial answers require missing_aspects")
        if self.research_status == "insufficient" and not (self.limitations or self.missing_aspects):
            raise ValueError("insufficient answers require a limitation or missing aspect")
        return self


class RequestClarificationArguments(StrictModel):
    question: str = Field(min_length=1, max_length=1000)


class Objective(StrictModel):
    value: str = Field(min_length=1, max_length=240)


class Handle(StrictModel):
    handle: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=40)
    ref: dict[str, Any] = Field(default_factory=dict)
    objective: str = Field(min_length=1, max_length=240)
    remaining_uses: int = Field(default=1, ge=1)


class ToolEffect(StrictModel):
    """Code-derived state delta for one research action."""

    kind: Literal["navigation", "evidence", "mixed", "control", "none"]
    new_navigation: int = Field(default=0, ge=0)
    new_actionable_handles: int = Field(default=0, ge=0)
    new_observations: int = Field(default=0, ge=0)
    new_state_changes: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_kind(self) -> ToolEffect:
        has_navigation = self.new_navigation > 0 or self.new_actionable_handles > 0
        has_evidence = self.new_observations > 0
        has_control = self.new_state_changes > 0
        expected = (
            "mixed" if has_navigation and has_evidence
            else "evidence" if has_evidence
            else "navigation" if has_navigation
            else "control" if has_control
            else "none"
        )
        if self.kind != expected:
            raise ValueError("tool effect kind does not match its delta")
        return self


class Continuation(StrictModel):
    """A bounded next read represented by an existing opaque handle."""

    kind: str = Field(min_length=1, max_length=40)
    remaining: int = Field(ge=1)
    handle: str = Field(min_length=1, max_length=80)
    cursor: str | None = None
    continuation_id: str | None = Field(default=None, max_length=160)


class Budget(StrictModel):
    evidence_actions_remaining: int = Field(ge=0)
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
    claim_type: Literal["direct", "inference", "history_recall", "context_only"] = "direct"

    @model_validator(mode="after")
    def validate_support(self) -> AnswerBlock:
        if self.claim_type in {"direct", "inference"}:
            if not self.evidence_ids or self.history_message_ids:
                raise ValueError(
                    "document claims require evidence_ids and no history_message_ids"
                )
        elif self.claim_type == "history_recall":
            if self.evidence_ids or not self.history_message_ids:
                raise ValueError(
                    "history_recall claims require history_message_ids and no evidence_ids"
                )
        elif self.evidence_ids or self.history_message_ids:
            raise ValueError(
                "context_only claims cannot carry evidence or history references"
            )
        return self


class FinalAnswer(StrictModel):
    status: Literal["answered", "insufficient_evidence"]
    answer_blocks: list[AnswerBlock] = Field(default_factory=list)
    research_status: Literal["complete", "partial", "insufficient"] | None = None
    research_item_dispositions: list[ResearchItemDisposition] = Field(default_factory=list, max_length=256)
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
    call_id: str | None = Field(default=None, max_length=160)
    tool_name: str | None = Field(default=None, max_length=120)
    result_set_id: str | None = Field(default=None, max_length=120)
    state_changed: bool = False
    state_events: list[dict[str, Any]] = Field(default_factory=list)
    status: Literal["progress", "no_match", "blocked", "error"]
    effect: ToolEffect = Field(default_factory=lambda: ToolEffect(kind="none"))
    handles: list[dict[str, Any]] = Field(default_factory=list)
    observations: list[dict[str, Any]] = Field(default_factory=list)
    navigation: list[dict[str, Any]] = Field(default_factory=list)
    continuation: Continuation | None = None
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

    result = ToolResult.model_validate(dict(value))
    if result.status == "progress" and result.effect.kind == "none":
        raise ValueError("progress results require a positive state delta")
    if result.status != "progress" and result.effect.kind != "none":
        raise ValueError("non-progress results cannot report a state delta")
    return result


SubmitAnswerArguments.model_rebuild()


__all__ = [
    "AnswerBlock",
    "Budget",
    "Clarification",
    "Continuation",
    "ContinueResultArguments",
    "Decision",
    "FinalAnswer",
    "Handle",
    "InspectArguments",
    "ItemDisposition",
    "LedgerItem",
    "LedgerItemInput",
    "LedgerRevisionEvent",
    "ManageResearchLedgerArguments",
    "LocatePageArguments",
    "ManageResearchChecklistArguments",
    "Objective",
    "ReadTextArguments",
    "RecordVisualFindingsArguments",
    "RequestClarificationArguments",
    "ResearchItemDisposition",
    "ResearchLedger",
    "ResearchToolArguments",
    "SearchArguments",
    "SubmitAnswerArguments",
    "StrictModel",
    "ToolCall",
    "ToolEffect",
    "ToolResult",
    "ViewAssetArguments",
    "ViewPageArguments",
    "VisualFinding",
    "as_tool_result",
]

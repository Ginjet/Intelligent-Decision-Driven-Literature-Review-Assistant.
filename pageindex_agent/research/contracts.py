"""Strict contracts exchanged with the model adapter and research tools."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResearchToolArguments(StrictModel):
    objective: str = Field(min_length=1, max_length=240)
    evidence_task_ids: list[str] = Field(min_length=1, max_length=16)


class SearchArguments(ResearchToolArguments):
    bm25_query: str = Field(min_length=1, max_length=1000)
    semantic_query: str = Field(min_length=1, max_length=1000)
    doc_ids: list[str] | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_doc_ids(self) -> "SearchArguments":
        if self.doc_ids is not None:
            if not self.doc_ids:
                raise ValueError("doc_ids cannot be empty; use null for the full scope")
            if any(not item.strip() for item in self.doc_ids):
                raise ValueError("doc_ids must contain non-empty strings")
            if len(self.doc_ids) != len(set(self.doc_ids)):
                raise ValueError("doc_ids must not contain duplicates")
        return self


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


LedgerStatus = Literal[
    "open",
    "satisfied",
    "unsatisfied",
    "supported",
    "conflicted",
    "insufficient",
    "blocked",
    "cancelled",
]


class HistoricalCitationReference(StrictModel):
    """A citation from an earlier public turn in the same conversation."""

    source_turn_id: str = Field(min_length=1, max_length=120)
    citation_id: str = Field(pattern=r"^cite_[0-9]{3,}$")


class LedgerItem(StrictModel):
    item_id: str = Field(min_length=1, max_length=120)
    kind: Literal["response_requirement", "evidence_task"]
    requirement: str | None = Field(default=None, max_length=1000)
    question: str | None = Field(default=None, max_length=1000)
    status: LedgerStatus = "open"
    resolution: str = Field(default="", max_length=2000)
    reason: str = Field(default="", max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=64)
    history_citation_refs: list[HistoricalCitationReference] = Field(default_factory=list, max_length=64)
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_kind_and_status(self) -> "LedgerItem":
        if self.kind == "response_requirement":
            if not self.requirement or self.question is not None:
                raise ValueError("response requirements need requirement and no question")
            allowed = {"open", "satisfied", "unsatisfied", "cancelled"}
            if self.evidence_ids or self.history_citation_refs:
                raise ValueError("response requirements cannot carry evidence references")
        else:
            if not self.question or self.requirement is not None:
                raise ValueError("evidence tasks need question and no requirement")
            allowed = {"open", "supported", "conflicted", "insufficient", "blocked", "cancelled"}
        if self.status not in allowed:
            raise ValueError(f"{self.kind} does not accept status {self.status}")
        if self.status != "open" and not self.resolution.strip():
            raise ValueError("terminal ledger items require resolution")
        if self.status in {"unsatisfied", "insufficient", "blocked", "cancelled"} and not self.reason.strip():
            raise ValueError("this terminal status requires reason")
        if self.status in {"satisfied", "supported", "conflicted"} and self.reason.strip() and self.kind == "response_requirement":
            raise ValueError("satisfied response requirements do not accept a reason")
        return self


class LedgerItemInput(StrictModel):
    kind: Literal["response_requirement", "evidence_task"]
    text: str = Field(min_length=1, max_length=2000)


class LedgerUpdate(StrictModel):
    item_id: str = Field(min_length=1, max_length=120)
    status: LedgerStatus
    resolution: str = Field(min_length=1, max_length=2000)
    reason: str = Field(default="", max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=64)
    history_citation_refs: list[HistoricalCitationReference] = Field(default_factory=list, max_length=64)


class LedgerAuditEvent(StrictModel):
    event_id: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)
    operation: Literal["create", "add", "update"]
    affected_item_ids: list[str] = Field(default_factory=list, max_length=64)
    note: str = Field(min_length=1, max_length=1000)


class ResearchLedger(StrictModel):
    ledger_id: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)
    items: list[LedgerItem] = Field(min_length=1, max_length=256)
    audit_events: list[LedgerAuditEvent] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_unique_items(self) -> "ResearchLedger":
        ids = [item.item_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("ledger item IDs must be unique")
        event_ids = [event.event_id for event in self.audit_events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("ledger revision event IDs must be unique")
        return self


class ManageResearchLedgerArguments(StrictModel):
    objective: str = Field(min_length=1, max_length=240)
    action: Literal["create", "add", "update"]
    new_items: list[LedgerItemInput] = Field(default_factory=list, max_length=32)
    updates: list[LedgerUpdate] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> "ManageResearchLedgerArguments":
        update_ids = [item.item_id for item in self.updates]
        if len(update_ids) != len(set(update_ids)):
            raise ValueError("ledger update item IDs must be unique")
        if self.action == "create" and (not self.new_items or self.updates):
            raise ValueError("create requires new_items and no updates")
        if self.action == "add" and (not self.new_items or self.updates):
            raise ValueError("add requires new_items and no updates")
        if self.action == "update" and (not self.updates or self.new_items):
            raise ValueError("update requires updates and no new_items")
        return self


class VisualFinding(StrictModel):
    finding_type: Literal["transcription", "description", "inference"]
    text: str = Field(min_length=1, max_length=12000)
    location_hint: str = Field(default="", max_length=500)


class RecordVisualFindingsArguments(ResearchToolArguments):
    source_observation_id: str = Field(min_length=1, max_length=120)
    findings: list[VisualFinding] = Field(min_length=1, max_length=32)


class SubmitAnswerArguments(StrictModel):
    answer_blocks: list["AnswerBlock"] = Field(min_length=1, max_length=32)
    limitations: list[str] = Field(default_factory=list, max_length=32)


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
    continuation_id: str | None = Field(default=None, max_length=160)


class Budget(StrictModel):
    evidence_actions_remaining: int = Field(ge=0)
    no_progress_streak: int = Field(ge=0)
    max_no_progress: int = Field(ge=1)
    stop_reason: str | None = None


class Clarification(StrictModel):
    question: str = Field(min_length=1, max_length=1000)


class AnswerBlock(StrictModel):
    text: str = Field(min_length=1, max_length=12000)
    source: Literal["current_evidence", "history_evidence", "history_recall", "model_judgment"]
    evidence_ids: list[str] = Field(default_factory=list)
    history_message_ids: list[str] = Field(default_factory=list)
    history_citation_refs: list[HistoricalCitationReference] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_support(self) -> AnswerBlock:
        if self.source == "current_evidence" and (
            not self.evidence_ids or self.history_message_ids or self.history_citation_refs
        ):
            raise ValueError("current evidence blocks require evidence_ids only")
        if self.source == "history_evidence" and (
            self.evidence_ids or self.history_message_ids or not self.history_citation_refs
        ):
            raise ValueError("history evidence blocks require history_citation_refs only")
        if self.source == "history_recall" and (
            self.evidence_ids or self.history_citation_refs or not self.history_message_ids
        ):
            raise ValueError("history recall blocks require history_message_ids only")
        if self.source == "model_judgment" and (
            self.evidence_ids or self.history_message_ids or self.history_citation_refs
        ):
            raise ValueError("model judgment blocks cannot carry references")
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
    "Handle",
    "HistoricalCitationReference",
    "InspectArguments",
    "LedgerItem",
    "LedgerItemInput",
    "LedgerAuditEvent",
    "LedgerStatus",
    "LedgerUpdate",
    "ManageResearchLedgerArguments",
    "LocatePageArguments",
    "Objective",
    "ReadTextArguments",
    "RecordVisualFindingsArguments",
    "RequestClarificationArguments",
    "ResearchLedger",
    "ResearchToolArguments",
    "SearchArguments",
    "SubmitAnswerArguments",
    "StrictModel",
    "ToolEffect",
    "ToolResult",
    "ViewAssetArguments",
    "ViewPageArguments",
    "VisualFinding",
    "as_tool_result",
]

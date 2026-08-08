"""Transport-independent facts owned by the local Agent."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Conversation(StrictModel):
    conversation_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    scope_doc_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class CitationSnapshot(StrictModel):
    citation_id: str = Field(pattern=r"^cite_[0-9]{3,}$")
    doc_id: str = Field(min_length=1)
    document_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    document_name: str = Field(min_length=1)
    source_kind: Literal["markdown_lines", "pdf_page", "rendered_page", "asset"]
    node_id: str | None = None
    physical_page: int | None = Field(default=None, ge=1)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    asset_id: str | None = None
    availability: Literal["current", "stale", "deleted", "unknown"] = "unknown"
    provenance: Literal["current_turn", "history_turn"] = "current_turn"
    source_turn_id: str | None = None
    source_citation_id: str | None = None

    @model_validator(mode="after")
    def validate_locator(self) -> CitationSnapshot:
        if self.source_kind == "markdown_lines":
            if self.start_line is None or self.end_line is None:
                raise ValueError("markdown citations require a line range")
        elif self.source_kind in {"pdf_page", "rendered_page"}:
            if self.physical_page is None:
                raise ValueError("page citations require a physical page")
        elif self.source_kind == "asset" and not self.asset_id:
            raise ValueError("asset citations require an asset id")
        if self.start_line is not None and self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        if self.provenance == "history_turn" and (
            not self.source_turn_id or not self.source_citation_id
        ):
            raise ValueError("history citations require their source turn and citation")
        if self.provenance == "current_turn" and (
            self.source_turn_id is not None or self.source_citation_id is not None
        ):
            raise ValueError("current-turn citations cannot have a history source")
        return self


class ProgressRecord(StrictModel):
    kind: Literal["phase", "action", "evidence", "checkpoint", "output", "complete", "error"]
    message: str = Field(min_length=1)
    tool_name: str | None = None
    objective: str | None = None
    locator: dict[str, Any] = Field(default_factory=dict)
    effect: dict[str, Any] = Field(default_factory=dict)
    observation_count: int = Field(default=0, ge=0)
    budget: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    retryable: bool | None = None


class TurnRecord(StrictModel):
    turn_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    turn_number: int = Field(ge=1)
    retry_of_turn_id: str | None = None
    status: Literal["running", "paused", "completed", "failed", "interrupted"]
    scope_doc_ids: list[str]
    outcome: Literal["answered", "insufficient_evidence", "clarification_required"] | None = None
    research_status: Literal["complete", "partial", "insufficient"] | None = None
    stop_reason: str | None = None
    observed_revisions: dict[str, str] = Field(default_factory=dict)
    resolved_context: ResolvedTurnContext | None = None
    progress_events: list[ProgressRecord] = Field(default_factory=list)
    failure: PublicFailure | None = None
    public_visibility: bool = True
    replacement_turn_id: str | None = None
    started_at: str
    finished_at: str | None = None


class Message(StrictModel):
    message_id: str = Field(min_length=1)
    turn_id: str = Field(min_length=1)
    role: Literal["user", "assistant"]
    content: str
    citations: list[CitationSnapshot] = Field(default_factory=list)
    answer_blocks: list["AnswerBlockRecord"] = Field(default_factory=list)
    created_at: str


class AnswerBlockRecord(StrictModel):
    """Persisted provenance for one visible assistant-answer block."""

    text: str = Field(min_length=1, max_length=12000)
    source: Literal["current_evidence", "history_evidence", "history_recall", "model_judgment"]
    citation_ids: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_source(self) -> "AnswerBlockRecord":
        if self.source in {"current_evidence", "history_evidence"} and not self.citation_ids:
            raise ValueError("evidence answer blocks require citations")
        if self.source in {"history_recall", "model_judgment"} and self.citation_ids:
            raise ValueError("non-evidence answer blocks cannot have citations")
        return self


class DocumentSummary(StrictModel):
    doc_id: str = Field(min_length=1)
    document_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    document_type: Literal["pdf", "md"]
    doc_name: str = Field(min_length=1)
    doc_description: str = ""
    page_count: int | None = Field(default=None, ge=0)
    line_count: int | None = Field(default=None, ge=0)


class ContextAmbiguity(StrictModel):
    reason: str = Field(min_length=1)
    candidate_document_ids: list[str] = Field(min_length=2)
    clarification_question: str = Field(min_length=1)


class ResolvedTurnContext(StrictModel):
    dialogue_act: Literal["new_topic", "follow_up", "correction"]
    resolved_question: str = Field(min_length=1)
    active_document_ids: list[str] = Field(min_length=1)
    active_topic: str = Field(min_length=1)
    antecedent_turn_id: str | None = None
    replaced_topic: str | None = None
    confidence: float = Field(ge=0, le=1)
    ambiguity: ContextAmbiguity | None = None

    @model_validator(mode="after")
    def validate_document_ids(self) -> "ResolvedTurnContext":
        if len(self.active_document_ids) != len(set(self.active_document_ids)):
            raise ValueError("active_document_ids must be unique")
        if self.ambiguity is not None:
            candidates = self.ambiguity.candidate_document_ids
            if len(candidates) != len(set(candidates)):
                raise ValueError("candidate_document_ids must be unique")
        return self


class RecentTurn(StrictModel):
    turn_id: str
    user_message_id: str = ""
    assistant_message_id: str = ""
    user_content: str
    assistant_content: str
    citations: list[CitationSnapshot] = Field(default_factory=list)
    resolved_context: ResolvedTurnContext | None = None


class ResearchLimits(StrictModel):
    max_recent_chars: int = Field(default=12000, ge=1)
    max_actions: int = Field(default=12, ge=1)
    max_no_progress_actions: int = Field(default=3, ge=1)
    max_visual_actions: int = Field(default=3, ge=0)
    max_tool_calls: int | None = Field(default=None, ge=1)
    max_vision_calls: int | None = Field(default=None, ge=0)
    max_batch_items: int = Field(default=3, ge=1, le=20)
    max_description_chars: int = Field(default=4000, ge=100)
    max_attachment_bytes: int = Field(default=8_000_000, ge=1024)
    max_attachments: int = Field(default=4, ge=1)
    max_observation_chars: int = Field(default=12000, ge=1000)
    allow_degraded_search: bool = False
    model_timeout_seconds: float = Field(default=120, gt=0)
    context_window_tokens: int = Field(default=1_000_000, ge=1)
    max_output_tokens: int = Field(default=8_192, ge=1)
    turn_input_soft_limit: int = Field(default=900_000, ge=1)
    turn_input_hard_limit: int = Field(default=1_000_000, ge=1)
    protocol_margin_tokens: int = Field(default=8_192, ge=1)
    finalization_margin_tokens: int = Field(default=32_768, ge=1)

    @model_validator(mode="after")
    def apply_explicit_budget_names(self) -> ResearchLimits:
        if self.max_tool_calls is not None:
            self.max_actions = self.max_tool_calls
        if self.max_vision_calls is not None:
            self.max_visual_actions = self.max_vision_calls
        return self


class TurnRequest(StrictModel):
    turn_id: str
    conversation_id: str
    user_message_id: str = ""
    question: str = Field(min_length=1)
    scope_doc_ids: list[str] = Field(min_length=1)
    recent_turns: list[RecentTurn] = Field(default_factory=list)
    public_history: list[RecentTurn] = Field(default_factory=list)
    documents: list[DocumentSummary] = Field(default_factory=list)
    resolved_context: ResolvedTurnContext | None = None
    limits: ResearchLimits = Field(default_factory=ResearchLimits)


class TurnResult(StrictModel):
    outcome: Literal["answered", "insufficient_evidence", "clarification_required"]
    research_status: Literal["complete", "partial", "insufficient"] | None = None
    assistant_content: str = Field(min_length=1)
    citations: list[CitationSnapshot] = Field(default_factory=list)
    answer_blocks: list[AnswerBlockRecord] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    stop_reason: str = "completed"
    observed_revisions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_research_status(self) -> "TurnResult":
        if self.research_status in {"complete", "partial"} and self.outcome != "answered":
            raise ValueError("complete and partial research statuses require answered outcome")
        if self.research_status == "insufficient" and self.outcome != "insufficient_evidence":
            raise ValueError("insufficient research status requires insufficient_evidence outcome")
        if self.outcome == "clarification_required" and self.research_status is not None:
            raise ValueError("clarification results cannot have a research status")
        return self


class TerminalValidationIssue(StrictModel):
    code: str = Field(min_length=1, max_length=120)
    stage: Literal[
        "ledger_closure",
        "terminal_schema",
        "answer_source",
        "reference_validation",
        "citation_generation",
    ]
    path: list[str | int] = Field(default_factory=list, max_length=16)
    message: str = Field(min_length=1, max_length=500)
    item_ids: list[str] = Field(default_factory=list, max_length=64)
    evidence_ids: list[str] = Field(default_factory=list, max_length=64)


class TerminalSubmissionFailure(StrictModel):
    attempt: int = Field(ge=1, le=3)
    issues: list[TerminalValidationIssue] = Field(min_length=1, max_length=33)


class PublicFailure(StrictModel):
    failure_code: Literal[
        "pageindex_unavailable",
        "provider_unavailable",
        "stale_revision",
        "invalid_model_output",
        "invalid_terminal_submission",
        "terminal_submission_exhausted",
        "model_unavailable",
        "context_capacity_exhausted",
        "context_limit",
        "ledger_required",
        "ledger_item_coverage_mismatch",
        "completion_basis_required",
        "item_still_open",
        "invalid_item_disposition",
        "invalid_ledger_revision",
        "context_only_document_claim",
        "invalid_evidence_reference",
        "scope_violation",
        "no_progress_limit",
        "tool_call_limit",
        "internal_error",
    ]
    retryable: bool
    public_message: str = Field(min_length=1)
    terminal_attempts: list[TerminalSubmissionFailure] = Field(default_factory=list, max_length=3)


class TurnSummary(StrictModel):
    """Lightweight metadata used to navigate a long conversation."""

    turn_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    turn_number: int = Field(ge=1)
    retry_of_turn_id: str | None = None
    status: Literal["running", "paused", "completed", "failed", "interrupted"]
    outcome: Literal["answered", "insufficient_evidence", "clarification_required"] | None = None
    research_status: Literal["complete", "partial", "insufficient"] | None = None
    failure: PublicFailure | None = None
    question: str = ""
    started_at: str
    finished_at: str | None = None


class Attempt(StrictModel):
    attempt_id: str = Field(min_length=1)
    turn_id: str = Field(min_length=1)
    attempt_number: int = Field(default=1, ge=1)
    source_attempt_id: str | None = None
    resume_reason: Literal["initial", "manual_continue", "error_recovery", "startup_recovery"] = "initial"
    protocol_fingerprint: str = "unconfigured"
    status: Literal["running", "paused", "completed", "error", "interrupted"]
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    checkpoint_ref: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: str
    finished_at: str | None = None


class Checkpoint(StrictModel):
    checkpoint_id: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    schema_version: int = Field(ge=1)
    revision_fingerprint: str = Field(min_length=1)
    state: dict[str, Any] = Field(default_factory=dict)
    digest: str = Field(min_length=1)
    created_at: str


class TraceEvent(StrictModel):
    event_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    turn_id: str = Field(min_length=1)
    attempt_id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


Message.model_rebuild()
TurnRecord.model_rebuild()


__all__ = [
    "AnswerBlockRecord",
    "Attempt",
    "Checkpoint",
    "CitationSnapshot",
    "Conversation",
    "DocumentSummary",
    "Message",
    "PublicFailure",
    "ProgressRecord",
    "RecentTurn",
    "ResearchLimits",
    "TurnRecord",
    "TurnRequest",
    "TurnResult",
    "TurnSummary",
    "TraceEvent",
    "utc_now",
]

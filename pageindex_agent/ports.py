"""Narrow seams between the Agent's business workflow and adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from typing import Any, Protocol

from .domain import (
    Conversation,
    DocumentSummary,
    Message,
    PublicFailure,
    ProgressRecord,
    RecentTurn,
    ResolvedTurnContext,
    TurnRecord,
    TurnRequest,
    TurnResult,
    TurnSummary,
)
from .model_contracts import ModelStep, ModelStepInput


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    kind: Literal["phase", "action", "evidence", "checkpoint", "output", "complete", "error"]
    message: str
    tool_name: str | None = None
    objective: str | None = None
    locator: Mapping[str, Any] | None = None
    effect: Mapping[str, Any] | None = None
    handle_kinds: tuple[str, ...] = ()
    observation_count: int = 0
    budget: Mapping[str, Any] | None = None
    error_code: str | None = None
    retryable: bool | None = None


ProgressCallback = Callable[[ProgressEvent], None]
RetryCallback = Callable[..., None]


class ConversationRepository(Protocol):
    def create_conversation(self, title: str) -> Conversation: ...

    def list_conversations(self) -> list[Conversation]: ...

    def get_conversation(self, conversation_id: str) -> Conversation | None: ...

    def rename_conversation(self, conversation_id: str, title: str) -> Conversation: ...

    def delete_conversation(self, conversation_id: str) -> None: ...

    def delete_conversations(self, conversation_ids: Sequence[str]) -> int: ...

    def set_scope(self, conversation_id: str, doc_ids: Sequence[str]) -> Conversation: ...

    def remove_doc_from_scopes(self, doc_id: str) -> None: ...

    def begin_turn(
        self,
        conversation_id: str,
        question: str,
        scope_doc_ids: Sequence[str],
        retry_of_turn_id: str | None = None,
    ) -> TurnRecord: ...

    def complete_turn(
        self,
        turn_id: str,
        result: TurnResult,
        progress_events: Sequence[ProgressRecord] = (),
    ) -> TurnRecord: ...

    def set_turn_context(
        self,
        turn_id: str,
        resolved_context: ResolvedTurnContext,
    ) -> TurnRecord: ...

    def fail_turn(
        self,
        turn_id: str,
        failure: PublicFailure,
        progress_events: Sequence[ProgressRecord] = (),
    ) -> TurnRecord: ...

    def mark_running_interrupted(self) -> int: ...

    def get_turn(self, turn_id: str) -> TurnRecord | None: ...

    def get_user_message(self, turn_id: str) -> Message | None: ...

    def list_turns(self, conversation_id: str) -> list[TurnRecord]: ...

    def list_messages(self, conversation_id: str) -> list[Message]: ...

    def list_turn_summaries(self, conversation_id: str) -> list[TurnSummary]: ...

    def list_turns_window(self, conversation_id: str, offset: int, limit: int) -> list[TurnRecord]: ...

    def list_messages_window(self, conversation_id: str, offset: int, limit: int) -> list[Message]: ...

    def recent_completed_turns(self, conversation_id: str, max_turns: int, max_chars: int) -> list[RecentTurn]: ...

    def public_history(self, conversation_id: str) -> list[RecentTurn]: ...


class PageIndexManagementView(Protocol):
    def list_documents(self) -> list[DocumentSummary]: ...

    def list_document_refs(self) -> list[dict[str, str]]: ...

    def descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[DocumentSummary]: ...

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary: ...

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary: ...

    def delete_document(self, doc_id: str) -> Mapping[str, Any]: ...


class PageIndexResearchView(Protocol):
    def search(self, query: str, doc_ids: Sequence[str], *, levels: Sequence[str] | None = None) -> Mapping[str, Any]: ...

    def document_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def node_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def tree_roots(self, document_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]: ...

    def node_guide(self, node_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]: ...

    def document_tree(self, document_ref: Mapping[str, str], token_budget: int) -> Mapping[str, Any]: ...

    def evidence_refs(self, node_refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def evidence_lines(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def parsed_pages(self, refs: Sequence[Mapping[str, Any]], include: Sequence[str] = ("text", "blocks", "assets")) -> list[Mapping[str, Any] | PublicFailure]: ...

    def rendered_pages(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def extracted_assets(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]: ...

    def document_source(self, ref: Mapping[str, str]) -> bytes: ...


class ModelTurnSession(Protocol):
    vision: bool

    def set_retry_callback(self, callback: RetryCallback | None) -> None: ...

    def next_step(self, step_input: ModelStepInput) -> ModelStep: ...

    def decide(
        self,
        request: TurnRequest,
        context: Mapping[str, Any],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
        must_finalize: bool = False,
    ) -> Any: ...

    def repair_structured_output(self, operation: str, raw_output: object) -> Any: ...


class TurnRunner(Protocol):
    def run(
        self,
        request: TurnRequest,
        progress: ProgressCallback | None = None,
        *,
        restored_context: Any | None = None,
        recovery_context: Mapping[str, Any] | None = None,
        hooks: Any | None = None,
    ) -> TurnResult: ...


class RunnerHooks(Protocol):
    """Application-owned hooks at stable state and ownership boundaries."""

    def commit_checkpoint(self, boundary: str, context: Any) -> None: ...

    def assert_attempt_active(self, stage: str) -> None: ...

    def record_internal_event(self, kind: str, metadata: Mapping[str, Any]) -> None: ...


__all__ = [
    "ConversationRepository",
    "ModelTurnSession",
    "PageIndexManagementView",
    "PageIndexResearchView",
    "ProgressCallback",
    "ProgressEvent",
    "RunnerHooks",
    "RetryCallback",
    "TurnRunner",
]

"""The only business entry point used by the Streamlit UI."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .domain import Conversation, DocumentSummary, Message, ProgressRecord, PublicFailure, ResearchLimits, TurnRecord, TurnRequest, TurnResult, TurnSummary
from .ports import ConversationRepository, PageIndexManagementView, ProgressCallback, ProgressEvent, TurnRunner
from .trace import bind_backend_trace


class AgentApplicationService:
    def __init__(self, repository: ConversationRepository, management: PageIndexManagementView, runner: TurnRunner, runtime: Any):
        self.repository = repository
        self.management = management
        self.runner = runner
        self.runtime = runtime

    def startup(self) -> int:
        return self.repository.mark_running_interrupted()

    def close(self) -> None:
        close = getattr(self.management, "close", None)
        if callable(close):
            close()
        close_repo = getattr(self.repository, "close", None)
        if callable(close_repo):
            close_repo()

    def create_conversation(self, title: str = "New research") -> Conversation:
        return self.repository.create_conversation(title)

    def list_conversations(self) -> list[Conversation]:
        return self.repository.list_conversations()

    def get_conversation(self, conversation_id: str) -> Conversation:
        conversation = self.repository.get_conversation(conversation_id)
        if conversation is None:
            raise KeyError(conversation_id)
        return conversation

    def rename_conversation(self, conversation_id: str, title: str) -> Conversation:
        return self.repository.rename_conversation(conversation_id, title)

    def delete_conversation(self, conversation_id: str) -> None:
        self.repository.delete_conversation(conversation_id)

    def get_scope(self, conversation_id: str) -> list[str]:
        return self.get_conversation(conversation_id).scope_doc_ids

    def set_scope(self, conversation_id: str, doc_ids: Sequence[str]) -> Conversation:
        values = list(dict.fromkeys(doc_ids))
        if values:
            current = {document.doc_id for document in self.list_documents()}
            missing = [doc_id for doc_id in values if doc_id not in current]
            if missing:
                raise ValueError("One or more selected documents are unavailable.")
        return self.repository.set_scope(conversation_id, values)

    def list_documents(self) -> list[DocumentSummary]:
        return self.management.list_documents()

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self.management.upload_document(filename, content, mode)

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self.management.replace_document(doc_id, filename, content, mode)

    def delete_document(self, doc_id: str) -> Mapping[str, Any]:
        payload = self.management.delete_document(doc_id)
        self.repository.remove_doc_from_scopes(doc_id)
        return payload

    def history(self, conversation_id: str) -> tuple[list[TurnRecord], list[Message]]:
        self.get_conversation(conversation_id)
        turns = self.repository.list_turns(conversation_id)
        messages = self.repository.list_messages(conversation_id)
        return turns, self._annotate_citations(messages)

    def turn_summaries(self, conversation_id: str) -> list[TurnSummary]:
        self.get_conversation(conversation_id)
        return self.repository.list_turn_summaries(conversation_id)

    def history_window(
        self,
        conversation_id: str,
        offset: int,
        limit: int,
        *,
        document_revisions: Mapping[str, str] | None = None,
    ) -> tuple[list[TurnRecord], list[Message]]:
        self.get_conversation(conversation_id)
        turns = self.repository.list_turns_window(conversation_id, offset, limit)
        messages = self.repository.list_messages_window(conversation_id, offset, limit)
        return turns, self._annotate_citations(messages, document_revisions=document_revisions)

    def _annotate_citations(
        self,
        messages: list[Message],
        *,
        document_revisions: Mapping[str, str] | None = None,
    ) -> list[Message]:
        if document_revisions is None:
            try:
                refs = {item["doc_id"]: item["document_revision"] for item in self.management.list_document_refs()}
            except Exception:
                refs = None
        else:
            refs = dict(document_revisions)
        result: list[Message] = []
        for message in messages:
            citations = []
            for citation in message.citations:
                status = "unknown" if refs is None else ("deleted" if citation.doc_id not in refs else "current" if refs[citation.doc_id] == citation.document_revision else "stale")
                citations.append(citation.model_copy(update={"availability": status}))
            result.append(message.model_copy(update={"citations": citations}))
        return result

    def submit_turn(self, conversation_id: str, question: str, progress: ProgressCallback | None = None, *, retry_of_turn_id: str | None = None) -> TurnResult | PublicFailure:
        conversation = self.get_conversation(conversation_id)
        question = question.strip()
        if not question:
            raise ValueError("Question cannot be empty")
        if not conversation.scope_doc_ids:
            raise ValueError("Select at least one document before asking a question.")
        turn = self.repository.begin_turn(conversation_id, question, conversation.scope_doc_ids, retry_of_turn_id)
        progress_events: list[ProgressRecord] = []

        def capture_progress(event: ProgressEvent) -> None:
            record = ProgressRecord(kind=event.kind, message=event.message)
            if not progress_events or progress_events[-1] != record:
                progress_events.append(record)
            if progress is not None:
                progress(event)

        try:
            with bind_backend_trace(conversation_id, turn.turn_id):
                documents = self._scope_documents(conversation.scope_doc_ids)
                recent = self.repository.recent_completed_turns(conversation_id, self.runtime.max_recent_turns, self.runtime.max_recent_chars)
                request = TurnRequest(
                    turn_id=turn.turn_id,
                    conversation_id=conversation_id,
                    question=question,
                    scope_doc_ids=list(turn.scope_doc_ids),
                    recent_turns=recent,
                    documents=documents,
                    limits=ResearchLimits(
                        max_recent_chars=int(getattr(self.runtime, "max_recent_chars", 12000)),
                        max_actions=int(getattr(self.runtime, "max_actions", 12)),
                        max_no_progress_actions=int(getattr(self.runtime, "max_no_progress_actions", 3)),
                        max_visual_actions=int(getattr(self.runtime, "max_visual_actions", 3)),
                        max_batch_items=int(getattr(self.runtime, "max_batch_items", 3)),
                        max_attachment_bytes=int(getattr(self.runtime, "max_attachment_bytes", 8_000_000)),
                        max_attachments=int(getattr(self.runtime, "max_attachments", 4)),
                        max_observation_chars=int(getattr(self.runtime, "max_observation_chars", 12000)),
                        allow_degraded_search=bool(getattr(self.runtime, "allow_degraded_search", False)),
                        model_timeout_seconds=float(getattr(self.runtime, "model_timeout_seconds", 120)),
                    ),
                )
                result = self.runner.run(request, capture_progress)
        except Exception as exc:
            failure = self._failure(exc)
            self.repository.fail_turn(turn.turn_id, failure, progress_events)
            return failure
        self.repository.complete_turn(turn.turn_id, result, progress_events)
        return result

    def retry_turn(self, turn_id: str, progress: ProgressCallback | None = None) -> TurnResult | PublicFailure:
        turn = self.repository.get_turn(turn_id)
        if turn is None:
            raise KeyError(turn_id)
        if turn.status not in {"failed", "interrupted"}:
            raise ValueError("Only failed or interrupted turns can be retried.")
        if any(
            candidate.retry_of_turn_id == turn_id
            for candidate in self.repository.list_turns(turn.conversation_id)
        ):
            return PublicFailure(
                failure_code="internal_error",
                retryable=False,
                public_message="A retry attempt already exists for this turn.",
            )
        message = self.repository.get_user_message(turn_id)
        if message is None:
            raise ValueError("The original question is unavailable.")
        return self.submit_turn(turn.conversation_id, message.content, progress, retry_of_turn_id=turn_id)

    def _scope_documents(self, scope: Sequence[str]) -> list[DocumentSummary]:
        refs = self.management.list_document_refs()
        by_id = {item["doc_id"]: item for item in refs}
        missing = [doc_id for doc_id in scope if doc_id not in by_id]
        if missing:
            raise ValueError("A selected document is no longer available.")
        values = self.management.descriptors([by_id[doc_id] for doc_id in scope])
        if len(values) != len(scope):
            raise ValueError("PageIndex returned incomplete document descriptors.")
        return values

    @staticmethod
    def _failure(error: Exception) -> PublicFailure:
        code = getattr(error, "code", "internal_error")
        if code not in {"pageindex_unavailable", "provider_unavailable", "stale_revision", "invalid_model_output", "internal_error"}:
            code = "internal_error"
        message = getattr(error, "public_message", None)
        messages = {
            "pageindex_unavailable": "PageIndex is unavailable. The turn can be retried.",
            "provider_unavailable": "The model provider is unavailable. The turn can be retried.",
            "stale_revision": "A selected document changed during the turn. Retry to read one revision.",
            "invalid_model_output": "The model returned an unusable research result. The turn can be retried.",
            "internal_error": "The turn could not be completed.",
        }
        safe_message = messages[code]
        if isinstance(message, str) and code == "stale_revision":
            safe_message = message
        return PublicFailure(failure_code=code, retryable=bool(getattr(error, "retryable", True)), public_message=safe_message)


__all__ = ["AgentApplicationService"]

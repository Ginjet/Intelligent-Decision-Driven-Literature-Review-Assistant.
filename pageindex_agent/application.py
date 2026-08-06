"""The only business entry point used by the Streamlit UI."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .domain import Conversation, DocumentSummary, Message, ProgressRecord, PublicFailure, ResearchLimits, TurnRecord, TurnRequest, TurnResult, TurnSummary
from .ports import ConversationRepository, PageIndexManagementView, ProgressCallback, ProgressEvent, TurnRunner
from contextlib import nullcontext

from .context_resolution import fallback_resolve_context, validate_resolved_context
from .domain import ResolvedTurnContext
from .trace import bind_agent_trace, bind_backend_trace, record_agent_event


class PauseRequested(RuntimeError):
    """Internal control flow used to stop a cooperative research run."""


class AgentApplicationService:
    def __init__(self, repository: ConversationRepository, management: PageIndexManagementView, runner: TurnRunner, runtime: Any, trace_store: Any | None = None, model_profile: Any | None = None, context_resolver: Callable[..., ResolvedTurnContext] | None = None):
        self.repository = repository
        self.management = management
        self.runner = runner
        self.runtime = runtime
        self.trace_store = trace_store
        self.model_profile = model_profile
        self.context_resolver = context_resolver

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

    def delete_conversations(self, conversation_ids: Sequence[str]) -> int:
        return self.repository.delete_conversations(conversation_ids)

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

    def delete_documents(self, doc_ids: Sequence[str]) -> int:
        deleted = 0
        for doc_id in dict.fromkeys(doc_ids):
            self.delete_document(doc_id)
            deleted += 1
        return deleted

    def history(self, conversation_id: str) -> tuple[list[TurnRecord], list[Message]]:
        self.get_conversation(conversation_id)
        turns = [item for item in self.repository.list_turns(conversation_id) if item.public_visibility]
        visible_turn_ids = {item.turn_id for item in turns}
        messages = [item for item in self.repository.list_messages(conversation_id) if item.turn_id in visible_turn_ids]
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
        turns = [item for item in self.repository.list_turns_window(conversation_id, offset, limit) if item.public_visibility]
        visible_turn_ids = {item.turn_id for item in turns}
        messages = [item for item in self.repository.list_messages_window(conversation_id, offset, limit) if item.turn_id in visible_turn_ids]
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
        return self.execute_turn(turn.turn_id, progress)

    def execute_turn(
        self,
        turn_id: str,
        progress: ProgressCallback | None = None,
        *,
        should_pause: Callable[[], bool] | None = None,
    ) -> TurnResult | PublicFailure:
        """Execute an already persisted turn, allowing gateway-side async work."""

        turn = self.repository.get_turn(turn_id)
        if turn is None:
            raise KeyError(turn_id)
        self.get_conversation(turn.conversation_id)
        message = self.repository.get_user_message(turn_id)
        if message is None:
            raise ValueError("The original question is unavailable.")
        history_reader = getattr(self.repository, "public_history", None)
        public_history = history_reader(turn.conversation_id) if callable(history_reader) else self.repository.recent_completed_turns(turn.conversation_id, 1_000_000, 1_000_000_000)
        context_window = int(getattr(self.model_profile, "context_window_tokens", getattr(self.runtime, "context_window_tokens", 1_000_000)))
        max_output_tokens = int(getattr(self.model_profile, "max_output_tokens", getattr(self.runtime, "max_output_tokens", 8_192)))
        protocol_margin = int(getattr(self.runtime, "protocol_margin_tokens", 8_192))
        finalization_margin = int(getattr(self.runtime, "finalization_margin_tokens", 32_768))
        estimated_input_tokens = sum(
            len(item.user_content) + len(item.assistant_content)
            for item in public_history
        ) // 4 + len(message.content) // 4 + len(turn.scope_doc_ids) * 32
        if estimated_input_tokens > context_window - max_output_tokens - protocol_margin:
            failure = PublicFailure(
                failure_code="context_capacity_exhausted",
                retryable=False,
                public_message="The complete public conversation history no longer fits the active model context window.",
            )
            self.repository.fail_turn(turn_id, failure)
            return failure
        progress_events: list[ProgressRecord] = []

        def capture_progress(event: ProgressEvent) -> None:
            if should_pause is not None and should_pause():
                raise PauseRequested
            record = ProgressRecord(
                kind=event.kind,
                message=event.message,
                tool_name=event.tool_name,
                objective=event.objective,
                locator=dict(event.locator or {}),
                effect=dict(event.effect or {}),
                observation_count=event.observation_count,
                budget=dict(event.budget or {}),
                error_code=event.error_code,
                retryable=event.retryable,
            )
            if not progress_events or progress_events[-1] != record:
                progress_events.append(record)
            if progress is not None:
                progress(event)
            record_agent_event(
                "agent.progress",
                payload={
                    "kind": event.kind,
                    "message": event.message,
                    "tool_name": event.tool_name,
                    "objective": event.objective,
                    "locator": dict(event.locator or {}),
                    "effect": dict(event.effect or {}),
                    "handle_kinds": list(event.handle_kinds),
                    "observation_count": event.observation_count,
                    "budget": dict(event.budget or {}),
                    "error_code": event.error_code,
                    "retryable": event.retryable,
                },
            )

        try:
            trace_context = bind_agent_trace(self.trace_store, turn.conversation_id, turn.turn_id) if self.trace_store is not None else nullcontext()
            with bind_backend_trace(turn.conversation_id, turn.turn_id), trace_context:
                record_agent_event("agent.turn.started", payload={"question_chars": len(message.content), "scope_count": len(turn.scope_doc_ids)})
                documents = self._scope_documents(turn.scope_doc_ids)
                recent = public_history
                resolved_context = turn.resolved_context
                resolution_source = "persisted"
                if resolved_context is None:
                    fallback = fallback_resolve_context(
                        message.content,
                        documents,
                        recent,
                    )
                    resolved_context = fallback
                    resolution_source = "rules"
                    if (
                        self.context_resolver is not None
                        and (
                            fallback.confidence < 0.9
                            or fallback.ambiguity is not None
                        )
                    ):
                        try:
                            candidate = self.context_resolver(
                                conversation_id=turn.conversation_id,
                                question=message.content,
                                documents=documents,
                                history=recent,
                            )
                            resolved_context = validate_resolved_context(
                                candidate,
                                question=message.content,
                                documents=documents,
                                history=recent,
                                fallback=fallback,
                            )
                            resolution_source = "model"
                        except Exception as exc:
                            record_agent_event(
                                "agent.context.fallback",
                                payload={
                                    "error_type": type(exc).__name__,
                                    "fallback_dialogue_act": fallback.dialogue_act,
                                },
                            )
                    persist_context = getattr(self.repository, "set_turn_context", None)
                    if callable(persist_context):
                        persist_context(turn.turn_id, resolved_context)
                record_agent_event(
                    "agent.context.resolved",
                    payload={
                        "source": resolution_source,
                        "context": resolved_context.model_dump(mode="json"),
                    },
                )
                request = TurnRequest(
                    turn_id=turn.turn_id,
                    conversation_id=turn.conversation_id,
                    user_message_id=message.message_id,
                    question=message.content,
                    scope_doc_ids=list(turn.scope_doc_ids),
                    recent_turns=recent,
                    public_history=recent,
                    documents=documents,
                    resolved_context=resolved_context,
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
                        context_window_tokens=context_window,
                        max_output_tokens=max_output_tokens,
                        turn_input_soft_limit=int(getattr(self.runtime, "turn_input_soft_limit", 900_000)),
                        turn_input_hard_limit=int(getattr(self.runtime, "turn_input_hard_limit", 1_000_000)),
                        protocol_margin_tokens=protocol_margin,
                        finalization_margin_tokens=finalization_margin,
                    ),
                )
                if resolved_context.ambiguity is not None:
                    result = TurnResult(
                        outcome="clarification_required",
                        assistant_content=resolved_context.ambiguity.clarification_question,
                        stop_reason="clarification_required",
                    )
                else:
                    result = self.runner.run(request, capture_progress)
        except PauseRequested:
            pause = getattr(self.repository, "pause_turn", None)
            if callable(pause):
                pause(turn_id, progress_events)
            raise
        except Exception as exc:
            failure = self._failure(exc)
            self.repository.fail_turn(turn.turn_id, failure, progress_events)
            record_agent_event("agent.turn.failed", payload={"code": failure.failure_code, "retryable": failure.retryable})
            return failure
        self.repository.complete_turn(turn.turn_id, result, progress_events)
        record_agent_event("agent.turn.completed", payload={"outcome": result.outcome, "research_status": result.research_status, "citation_count": len(result.citations)})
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
        if code not in {
            "pageindex_unavailable", "provider_unavailable", "model_unavailable", "stale_revision",
            "invalid_model_output", "invalid_terminal_submission", "context_capacity_exhausted", "context_limit", "ledger_required",
            "ledger_item_coverage_mismatch", "completion_basis_required", "item_still_open",
            "invalid_item_disposition", "invalid_ledger_revision", "context_only_document_claim",
            "invalid_evidence_reference", "scope_violation", "no_progress_limit", "tool_call_limit",
            "internal_error",
        }:
            code = "internal_error"
        message = getattr(error, "public_message", None)
        messages = {
            "pageindex_unavailable": "PageIndex is unavailable. The turn can be retried.",
            "provider_unavailable": "The model provider is unavailable. The turn can be retried.",
            "model_unavailable": "The model provider returned a failed response. The turn can be retried.",
            "context_capacity_exhausted": "The complete conversation history exceeds the active model context window.",
            "context_limit": "The active research turn reached its model context limit.",
            "ledger_required": "The research turn must create a Research Ledger before answering.",
            "ledger_item_coverage_mismatch": "Every declared Research Ledger item needs exactly one disposition.",
            "completion_basis_required": "Every Research Ledger item needs a completion basis.",
            "item_still_open": "All Research Ledger items must be closed before answering.",
            "invalid_item_disposition": "A Research Ledger disposition is invalid for the current boundary.",
            "invalid_ledger_revision": "The Research Ledger revision is invalid or removes a declared item.",
            "context_only_document_claim": "Context-only answers cannot claim document facts.",
            "invalid_evidence_reference": "The answer cited invalid current-turn evidence.",
            "scope_violation": "The research reference is outside the frozen scope.",
            "no_progress_limit": "The research turn reached its no-progress limit.",
            "tool_call_limit": "The research turn reached its tool-call limit.",
            "stale_revision": "A selected document changed during the turn. Retry to read one revision.",
            "invalid_model_output": "The model returned an unusable research result. The turn can be retried.",
            "invalid_terminal_submission": "The model returned an invalid terminal research submission.",
            "internal_error": "The turn could not be completed.",
        }
        safe_message = messages[code]
        if isinstance(message, str) and code == "stale_revision":
            safe_message = message
        return PublicFailure(failure_code=code, retryable=bool(getattr(error, "retryable", True)), public_message=safe_message)


__all__ = ["AgentApplicationService", "PauseRequested"]

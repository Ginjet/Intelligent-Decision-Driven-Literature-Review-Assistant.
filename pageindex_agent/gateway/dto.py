"""Transport DTOs for the Agent workspace gateway.

The gateway deliberately projects Agent domain objects into a stable camelCase
HTTP shape.  React never consumes repository rows or PageIndex internal types.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..domain import CitationSnapshot, Conversation, DocumentSummary, Message, TurnRecord


class GatewayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class CommandRequest(GatewayModel):
    command_id: str = Field(alias="commandId", min_length=8, max_length=100)


class SubmitRequest(CommandRequest):
    question: str = Field(min_length=1, max_length=20_000)


class RenameRequest(GatewayModel):
    title: str = Field(min_length=1, max_length=200)


class ScopeRequest(GatewayModel):
    doc_ids: list[str] = Field(alias="docIds", max_length=50)


class BatchDocumentDeleteRequest(GatewayModel):
    document_ids: list[str] = Field(alias="documentIds", max_length=50)


class ModelSelectionRequest(GatewayModel):
    profile_id: str = Field(alias="profileId", min_length=1, max_length=100)


class ErrorBody(GatewayModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class GatewayEnvelope(GatewayModel):
    conversation_id: str | None = Field(default=None, alias="conversationId")
    turn_id: str | None = Field(default=None, alias="turnId")
    attempt_id: str | None = Field(default=None, alias="attemptId")
    status: str | None = None
    data: Any = None
    error: ErrorBody | None = None


def envelope(
    *,
    data: Any = None,
    status: str | None = None,
    conversation_id: str | None = None,
    turn_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    return GatewayEnvelope(
        conversationId=conversation_id,
        turnId=turn_id,
        attemptId=attempt_id,
        status=status,
        data=data,
    ).model_dump(by_alias=True, exclude_none=True)


def failure_envelope(
    code: str,
    message: str,
    *,
    status: str | None = None,
    details: dict[str, Any] | None = None,
    conversation_id: str | None = None,
    turn_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    return GatewayEnvelope(
        conversationId=conversation_id,
        turnId=turn_id,
        attemptId=attempt_id,
        status=status,
        error=ErrorBody(code=code, message=message, details=details or {}),
    ).model_dump(by_alias=True, exclude_none=True)


def citation_payload(value: CitationSnapshot) -> dict[str, Any]:
    return {
        "citationId": value.citation_id,
        "docId": value.doc_id,
        "documentRevision": value.document_revision,
        "documentName": value.document_name,
        "sourceKind": value.source_kind,
        "nodeId": value.node_id,
        "physicalPage": value.physical_page,
        "startLine": value.start_line,
        "endLine": value.end_line,
        "assetId": value.asset_id,
        "availability": value.availability,
        "provenance": value.provenance,
        "sourceTurnId": value.source_turn_id,
        "sourceCitationId": value.source_citation_id,
    }


def document_payload(value: DocumentSummary) -> dict[str, Any]:
    return {
        "docId": value.doc_id,
        "revision": value.document_revision,
        "documentRevision": value.document_revision,
        "type": value.document_type,
        "name": value.doc_name,
        "description": value.doc_description,
        "pageCount": value.page_count,
        "lineCount": value.line_count,
        "availability": "current",
    }


def conversation_payload(value: Conversation, *, turn_count: int = 0, active_status: str = "idle") -> dict[str, Any]:
    return {
        "conversationId": value.conversation_id,
        "title": value.title,
        "scopeDocIds": value.scope_doc_ids,
        "createdAt": value.created_at,
        "updatedAt": value.updated_at,
        "turnCount": turn_count,
        "activeStatus": active_status,
    }


def message_payload(value: Message) -> dict[str, Any]:
    return {
        "messageId": value.message_id,
        "turnId": value.turn_id,
        "role": value.role,
        "content": value.content,
        "citations": [citation_payload(item) for item in value.citations],
        "answerBlocks": [
            {
                "text": item.text,
                "source": item.source,
                "citationIds": item.citation_ids,
            }
            for item in value.answer_blocks
        ],
        "createdAt": value.created_at,
    }


def turn_payload(
    value: TurnRecord,
    messages: list[Message] | None = None,
    *,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    progress_events: list[dict[str, Any]] = []
    for item in value.progress_events:
        event = {"kind": item.kind, "message": item.message}
        optional_fields = {
            "toolName": item.tool_name,
            "objective": item.objective,
            "locator": item.locator,
            "effect": item.effect,
            "observationCount": item.observation_count or None,
            "budget": item.budget,
            "errorCode": item.error_code,
            "retryable": item.retryable,
        }
        event.update({key: field for key, field in optional_fields.items() if field not in (None, {}, [])})
        progress_events.append(event)
    return {
        "turnId": value.turn_id,
        "conversationId": value.conversation_id,
        "turnNumber": value.turn_number,
        "retryOfTurnId": value.retry_of_turn_id,
        "status": value.status,
        "scopeDocIds": value.scope_doc_ids,
        "outcome": value.outcome,
        "researchStatus": value.research_status,
        "stopReason": value.stop_reason,
        "observedRevisions": value.observed_revisions,
        "progressEvents": progress_events,
        "failure": (
            {
                "failureCode": value.failure.failure_code,
                "retryable": value.failure.retryable,
                "publicMessage": value.failure.public_message,
                "terminalAttempts": [
                    {
                        "attempt": item.attempt,
                        "issues": [
                            {
                                "code": issue.code,
                                "stage": issue.stage,
                                "path": issue.path,
                                "message": issue.message,
                                "itemIds": issue.item_ids,
                                "evidenceIds": issue.evidence_ids,
                            }
                            for issue in item.issues
                        ],
                    }
                    for item in value.failure.terminal_attempts
                ],
            }
            if value.failure
            else None
        ),
        "messages": [message_payload(item) for item in messages or []],
        "startedAt": value.started_at,
        "finishedAt": value.finished_at,
        "execution": execution,
    }


__all__ = [
    "CommandRequest",
    "BatchDocumentDeleteRequest",
    "ErrorBody",
    "GatewayEnvelope",
    "ModelSelectionRequest",
    "RenameRequest",
    "ScopeRequest",
    "SubmitRequest",
    "citation_payload",
    "conversation_payload",
    "document_payload",
    "envelope",
    "failure_envelope",
    "message_payload",
    "turn_payload",
]

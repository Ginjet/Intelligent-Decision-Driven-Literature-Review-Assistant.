"""HTTP client for the existing Agent Gateway (unchanged contract).

Uses only the public Gateway endpoints: create conversation, PUT scope,
POST question (turn submit), and GET turn.  No production import graph is
touched; this module talks to the Gateway over HTTP exactly like the React UI.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from .dataset import AnswerBlockAudit, CitationAudit, FailureEnvelope


class GatewayClientError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


TERMINAL_STATUSES = frozenset({"completed", "failed", "interrupted"})


def _envelope(payload: Mapping[str, Any], *, endpoint: str) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise GatewayClientError("invalid_response", f"Gateway returned invalid JSON for {endpoint}")
    error = payload.get("error")
    if isinstance(error, Mapping):
        code = str(error.get("code", "gateway_error"))
        message = str(error.get("message", "Gateway request failed."))
        raise GatewayClientError(code, message)
    return dict(payload)


def _require(payload: Mapping[str, Any], *keys: str, endpoint: str) -> tuple[Any, ...]:
    missing = [key for key in keys if payload.get(key) is None]
    if missing:
        raise GatewayClientError(
            "invalid_response",
            f"Gateway response for {endpoint} is missing: {', '.join(missing)}",
        )
    return tuple(payload[key] for key in keys)


class GatewayClient:
    """Thin HTTP client over the Gateway's public conversation/turn API."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 30,
        poll_interval_seconds: float = 2.0,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.poll_interval_seconds = poll_interval_seconds
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=10, read=timeout_seconds),
        )
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def health(self) -> Mapping[str, Any]:
        try:
            response = self._client.get("/health")
        except httpx.HTTPError as exc:
            raise GatewayClientError("gateway_unavailable", f"Gateway is unreachable: {exc}") from exc
        return _envelope(response.json(), endpoint="/health")

    def create_conversation(self, title: str) -> str:
        try:
            response = self._client.post("/api/v1/conversations", json={"title": title})
        except httpx.HTTPError as exc:
            raise GatewayClientError("gateway_unavailable", f"Could not create conversation: {exc}") from exc
        payload = _envelope(response.json(), endpoint="POST /api/v1/conversations")
        (conversation_id,) = _require(payload, "conversationId", endpoint="POST /api/v1/conversations")
        return str(conversation_id)

    def set_scope(self, conversation_id: str, doc_ids: Sequence[str]) -> list[str]:
        try:
            response = self._client.put(
                f"/api/v1/conversations/{conversation_id}/scope",
                json={"docIds": list(doc_ids)},
            )
        except httpx.HTTPError as exc:
            raise GatewayClientError("gateway_unavailable", f"Could not set scope: {exc}") from exc
        payload = _envelope(response.json(), endpoint=f"PUT /scope {conversation_id}")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise GatewayClientError("invalid_response", "Gateway scope response has no data")
        doc_ids_value = data.get("docIds")
        if not isinstance(doc_ids_value, list):
            raise GatewayClientError("invalid_response", "Gateway scope response has no docIds")
        return [str(item) for item in doc_ids_value]

    def submit_turn(self, conversation_id: str, question: str, command_id: str) -> tuple[str, str, list[str]]:
        try:
            response = self._client.post(
                f"/api/v1/conversations/{conversation_id}/turns",
                json={"question": question, "commandId": command_id},
            )
        except httpx.HTTPError as exc:
            raise GatewayClientError("gateway_unavailable", f"Could not submit turn: {exc}") from exc
        payload = _envelope(response.json(), endpoint="POST /turns")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise GatewayClientError("invalid_response", "Gateway submit response has no data")
        turn_id = data.get("turnId")
        attempt_id = data.get("attemptId")
        scope_doc_ids = data.get("scopeDocIds")
        if not isinstance(turn_id, str) or not isinstance(attempt_id, str):
            raise GatewayClientError("invalid_response", "Gateway submit response is missing turn/attempt ids")
        if not isinstance(scope_doc_ids, list):
            scope_doc_ids = []
        return turn_id, attempt_id, [str(item) for item in scope_doc_ids]

    def get_turn(self, turn_id: str) -> Mapping[str, Any]:
        try:
            response = self._client.get(f"/api/v1/turns/{turn_id}")
        except httpx.HTTPError as exc:
            raise GatewayClientError("gateway_unavailable", f"Could not read turn: {exc}") from exc
        payload = _envelope(response.json(), endpoint=f"GET /turns/{turn_id}")
        return payload

    def poll_terminal(
        self,
        turn_id: str,
        *,
        timeout_seconds: float,
        command_id: str,
    ) -> Mapping[str, Any]:
        """Poll a turn until it reaches a stable terminal state or times out.

        Returns the final envelope.  On timeout this raises GatewayClientError
        with code ``turn_timeout`` so the collector records ``agent_failure``
        (never a fake success).
        """
        deadline = time.monotonic() + timeout_seconds
        while True:
            payload = self.get_turn(turn_id)
            status = str(payload.get("status", ""))
            if status in TERMINAL_STATUSES:
                return payload
            if status == "paused":
                raise GatewayClientError(
                    "turn_paused",
                    "The research turn paused before reaching a terminal state.",
                )
            if time.monotonic() >= deadline:
                raise GatewayClientError(
                    "turn_timeout",
                    f"Research turn {turn_id} did not reach a terminal state within {timeout_seconds}s.",
                )
            time.sleep(self.poll_interval_seconds)


def extract_turn_record(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a Gateway turn envelope into a minimal collected record."""
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise GatewayClientError("invalid_response", "Turn envelope has no data")
    messages = data.get("messages")
    assistant_content = ""
    citations: list[CitationAudit] = []
    answer_blocks: list[AnswerBlockAudit] = []
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            assistant_content = str(message.get("content", ""))
            for item in message.get("citations", []):
                if isinstance(item, Mapping):
                    citations.append(
                        CitationAudit(
                            citation_id=str(item.get("citationId", "")),
                            doc_id=str(item.get("docId", "")),
                            document_revision=str(item.get("documentRevision", "")),
                            document_name=str(item.get("documentName", "")),
                            source_kind=str(item.get("sourceKind", "")),
                            physical_page=item.get("physicalPage"),
                            start_line=item.get("startLine"),
                            end_line=item.get("endLine"),
                            availability=str(item.get("availability", "current")),
                        )
                    )
            for item in message.get("answerBlocks", []):
                if isinstance(item, Mapping):
                    answer_blocks.append(
                        AnswerBlockAudit(
                            text=str(item.get("text", "")),
                            source=str(item.get("source", "")),
                            citation_ids=[str(v) for v in item.get("citationIds", [])],
                        )
                    )
    failure: FailureEnvelope | None = None
    raw_failure = data.get("failure")
    if isinstance(raw_failure, Mapping):
        failure = FailureEnvelope(
            code=str(raw_failure.get("failureCode", "unknown")),
            retryable=bool(raw_failure.get("retryable", False)),
            public_message=str(raw_failure.get("publicMessage", "")),
        )
    execution = data.get("execution")
    attempt_id = ""
    if isinstance(execution, Mapping):
        attempt_id = str(execution.get("attemptId", "") or "")
    return {
        "assistant_content": assistant_content,
        "citations": citations,
        "answer_blocks": answer_blocks,
        "failure": failure,
        "attempt_id": attempt_id,
    }


def derive_command_id(run_id: str, case_id: str, conversation_id: str | None = None) -> str:
    """Stable command id derived from run, case, and the collection attempt.

    Every (re-)collection creates a fresh conversation, so including the
    conversation id keeps the id unique across re-collections of the same
    case within one run.  Without it the gateway idempotency layer replays
    the original failed turn during fill instead of starting a new attempt.
    """
    if conversation_id:
        return f"eval-{run_id}-{case_id}-{conversation_id}"
    return f"eval-{run_id}-{case_id}"


__all__ = [
    "GatewayClient",
    "GatewayClientError",
    "TERMINAL_STATUSES",
    "derive_command_id",
    "extract_turn_record",
]

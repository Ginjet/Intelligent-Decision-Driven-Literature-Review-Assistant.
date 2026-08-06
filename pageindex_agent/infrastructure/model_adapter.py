"""Project-owned semantic model contract over Responses or explicit Chat."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from pydantic import ValidationError

from ..config import ModelProfile
from ..context_resolution import (
    CONTEXT_RESOLUTION_PROMPT,
    CONTEXT_RESOLUTION_SCHEMA,
    context_resolution_payload,
    fallback_resolve_context,
    validate_resolved_context,
)
from ..domain import DocumentSummary, RecentTurn, ResolvedTurnContext, TurnRequest
from ..model_contracts import ModelFailure, ModelFunctionCall, ModelStep, ModelStepInput, ModelUsage
from ..ports import RetryCallback
from ..trace import record_agent_event
from ..research.contracts import Decision, ToolCall
from ..research.prompts import FINALIZE_PROMPT, RESEARCH_DECISION_PROMPT, RESEARCH_FUNCTION_PROMPT, decision_prompt, repair_prompt
from .openai_transport import OpenAITransport, ProviderError


class InvalidModelOutput(RuntimeError):
    def __init__(
        self,
        message: str = "The model returned invalid structured output.",
        *,
        raw_output: object | None = None,
    ):
        super().__init__(message)
        self.code = "invalid_model_output"
        self.public_message = message
        self.retryable = True
        self.raw_output = raw_output


_ANSWER_BLOCK_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "evidence_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Current-turn observation IDs only, such as obs_001; never navigation handles such as h_001.",
        },
        "history_message_ids": {"type": "array", "items": {"type": "string"}},
        "claim_type": {"type": "string", "enum": ["direct", "inference", "history_recall", "context_only"]},
    },
    "required": ["text", "evidence_ids", "history_message_ids", "claim_type"],
    "additionalProperties": False,
}

_FINAL_ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "insufficient_evidence"]},
        "answer_blocks": {"type": "array", "items": _ANSWER_BLOCK_SCHEMA},
        "research_status": {"type": ["string", "null"], "enum": ["complete", "partial", "insufficient", None]},
        "research_item_dispositions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "research_item_id": {"type": "string"},
                "disposition": {"type": "string", "enum": ["supported", "conflicted", "insufficient", "blocked"]},
                "completion_basis": {"type": "string", "minLength": 1},
                "evidence_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Current-turn observation IDs only, such as obs_001; never navigation handles such as h_001.",
                },
                "missing": {"type": "string"},
            },
            "required": ["research_item_id", "disposition", "completion_basis", "evidence_ids", "missing"],
            "additionalProperties": False,
        }},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "missing_aspects": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "answer_blocks", "research_status", "research_item_dispositions", "limitations", "missing_aspects"],
    "additionalProperties": False,
}

_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["tool", "answer", "clarify"]},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "call_id": {"type": "string"},
                    "name": {"type": "string"},
                    # Some OpenAI-compatible structured-output gateways reject
                    # open objects with no declared properties. Tool calls from
                    # the native wire channel still carry an object; JSON
                    # decisions use a serialized object and are normalized below.
                    "arguments": {"type": "string"},
                },
                "required": ["call_id", "name", "arguments"],
                "additionalProperties": False,
            },
        },
        "final_answer": {"anyOf": [_FINAL_ANSWER_SCHEMA, {"type": "null"}]},
        "clarification": {
            "anyOf": [
                {
                    "type": "object",
                    "properties": {"question": {"type": "string"}},
                    "required": ["question"],
                    "additionalProperties": False,
                },
                {"type": "null"},
            ]
        },
    },
    "required": ["action", "tool_calls", "final_answer", "clarification"],
    "additionalProperties": False,
}


_NULLABLE_TOOL_ARGUMENTS = frozenset(
    {
        "handles",
        "doc_id",
        "node_id",
        "document_revision",
        "physical_page",
        "start_line",
        "end_line",
        "asset_id",
    }
)


def _normalize_tool_name(value: object) -> object:
    if not isinstance(value, str):
        return value
    for prefix in ("functions.", "function."):
        if value.startswith(prefix):
            return value[len(prefix) :]
    return value


def _normalize_tool_call(value: Mapping[str, Any], *, fallback_call_id: str = "call_1") -> dict[str, Any]:
    normalized = dict(value)
    call_id = normalized.get("call_id")
    if not isinstance(call_id, str) or not call_id.strip():
        normalized["call_id"] = fallback_call_id
    normalized["name"] = _normalize_tool_name(normalized.get("name"))
    arguments = normalized.get("arguments")
    if isinstance(arguments, Mapping):
        clean_arguments = dict(arguments)
        for key in _NULLABLE_TOOL_ARGUMENTS:
            if clean_arguments.get(key) == "null" or (key == "handles" and clean_arguments.get(key) == []):
                clean_arguments[key] = None
        normalized["arguments"] = clean_arguments
    return normalized


def _normalize_decision_payload(value: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(value)
    calls = normalized.get("tool_calls")
    if not isinstance(calls, list):
        return normalized
    normalized_calls: list[dict[str, Any]] = []
    for index, call in enumerate(calls, start=1):
        if not isinstance(call, Mapping):
            normalized_calls.append(dict(call) if isinstance(call, dict) else {})
            continue
        item = dict(call)
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments)
            except (TypeError, ValueError):
                parsed = None
            if not isinstance(parsed, dict):
                raise InvalidModelOutput(raw_output=value)
            item["arguments"] = parsed
        normalized_calls.append(_normalize_tool_call(item, fallback_call_id=f"call_{index}"))
    normalized["tool_calls"] = normalized_calls
    return normalized


class ModelTurnSession:
    def __init__(self, transport: OpenAITransport, profile: ModelProfile):
        self.transport = transport
        self.profile = profile
        self.vision = profile.vision
        self._attachments: dict[str, dict[str, str]] = {}
        self._retry_callback: RetryCallback | None = None
        self._instructions = RESEARCH_FUNCTION_PROMPT
        self._base_input: list[dict[str, Any]] = []
        self._tool_catalog: list[dict[str, Any]] = []
        self._replay_items: list[dict[str, Any]] = []
        self._prompt_cache_key = "research-function-loop.v4"
        self._turn_configured = False
        self._pending_call_ids: set[str] = set()

    def __enter__(self) -> "ModelTurnSession":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._attachments.clear()
        self._base_input.clear()
        self._tool_catalog.clear()
        self._replay_items.clear()
        self._turn_configured = False
        self._pending_call_ids.clear()

    def set_retry_callback(self, callback: RetryCallback | None) -> None:
        self._retry_callback = callback

    def add_attachment(self, attachment_ref: str, media_type: str, data_base64: str) -> None:
        if not self.vision or not media_type.startswith("image/") or not data_base64:
            raise InvalidModelOutput("The active model profile cannot accept this image.")
        self._attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def attachments_for(self, refs: Sequence[str]) -> list[dict[str, str]]:
        return [dict(self._attachments[ref]) for ref in refs if ref in self._attachments]

    def configure_turn(
        self,
        request: TurnRequest,
        context: Mapping[str, Any],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
        prompt_cache_key: str | None = None,
    ) -> None:
        """Freeze the public envelope and stable tool catalog for this session."""

        def input_item(role: str, payload: Mapping[str, Any]) -> dict[str, Any]:
            return {
                "role": role,
                "content": [
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            dict(payload),
                            ensure_ascii=False,
                            sort_keys=False,
                            separators=(",", ":"),
                        ),
                    }
                ],
            }

        raw_scope = context.get("allowed_scope", context.get("scope", {}))
        allowed_scope = dict(raw_scope) if isinstance(raw_scope, Mapping) else {}
        scope_envelope = {
            "type": "allowed_scope",
            "conversation_id": request.conversation_id,
            "scope_doc_ids": list(request.scope_doc_ids),
            "scope_fingerprint": allowed_scope.get("scope_fingerprint", ""),
            "documents": [
                dict(item)
                for item in allowed_scope.get("documents", [])
                if isinstance(item, Mapping)
            ],
            "capabilities": (
                dict(context.get("capabilities", {}))
                if isinstance(context.get("capabilities"), Mapping)
                else {}
            ),
        }
        base_input = [input_item("user", scope_envelope)]
        raw_history = context.get(
            "conversation_history", context.get("recent_context", {})
        )
        turns = raw_history.get("turns", []) if isinstance(raw_history, Mapping) else []
        for raw_turn in turns if isinstance(turns, list) else []:
            if not isinstance(raw_turn, Mapping):
                continue
            base_input.append(
                input_item(
                    "user",
                    {
                        "type": "user_turn",
                        "turn_id": raw_turn.get("turn_id", ""),
                        "user_message_id": raw_turn.get("user_message_id", ""),
                        "raw_question": raw_turn.get("user", ""),
                        "resolved_context": raw_turn.get("resolved_context"),
                    },
                )
            )
            base_input.append(
                input_item(
                    "assistant",
                    {
                        "type": "assistant_turn",
                        "turn_id": raw_turn.get("turn_id", ""),
                        "assistant_message_id": raw_turn.get(
                            "assistant_message_id", ""
                        ),
                        "content": raw_turn.get("assistant", ""),
                        "citations": [
                            dict(item)
                            for item in raw_turn.get("citation_locators", [])
                            if isinstance(item, Mapping)
                        ],
                    },
                )
            )
        raw_current = context.get("current_turn", {})
        current = dict(raw_current) if isinstance(raw_current, Mapping) else {}
        base_input.append(
            input_item(
                "user",
                {
                    "type": "user_turn",
                    "turn_id": current.get("turn_id", request.turn_id),
                    "user_message_id": current.get(
                        "user_message_id", request.user_message_id
                    ),
                    "raw_question": current.get("raw_question", request.question),
                    "resolved_context": current.get("resolved_context"),
                },
            )
        )
        self._base_input = base_input
        self._tool_catalog = [dict(item) for item in tools]
        cache_identity = json.dumps(
            [
                request.conversation_id,
                allowed_scope.get("scope_fingerprint", ""),
                self.profile.model,
                self.profile.prompt_version,
                self.profile.tool_schema_version,
                int(self.profile.vision),
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        cache_digest = hashlib.sha256(cache_identity.encode("utf-8")).hexdigest()[:24]
        self._prompt_cache_key = prompt_cache_key or f"research-function-loop.v4:{cache_digest}"
        self._turn_configured = True

    def next_step(self, step_input: ModelStepInput) -> ModelStep:
        if not self._turn_configured:
            self._base_input = [{"role": "user", "content": [{"type": "input_text", "text": "Continue the research turn."}]}]
            self._turn_configured = True
        unknown_outputs = [item.call_id for item in step_input.tool_outputs if item.call_id not in self._pending_call_ids]
        if unknown_outputs:
            raise InvalidModelOutput(raw_output={"unknown_call_ids": unknown_outputs})
        self._pending_call_ids.clear()
        replay = [dict(item) for item in self._replay_items]
        reply = self.transport.responses_step(
            instructions=f"{self._instructions}\n\n{FINALIZE_PROMPT}" if step_input.must_finalize else self._instructions,
            base_input=self._base_input,
            replay_items=replay,
            step_input=step_input,
            tools=(
                [
                    item
                    for item in self._tool_catalog
                    if item.get("name") in {
                        "manage_research_ledger",
                        "submit_answer",
                        *({"record_visual_findings"} if step_input.temporary_images else set()),
                    }
                ]
                if step_input.must_finalize
                else self._tool_catalog
            ),
            prompt_cache_key=self._prompt_cache_key,
            retry_callback=self._retry_callback,
        )
        if reply.status == "failed":
            return ModelStep(
                status="failed",
                request_id=reply.request_id,
                usage=ModelUsage.model_validate(reply.usage),
                failure=ModelFailure(code="model_unavailable", message="The model provider returned a failed response.", retryable=False, request_id=reply.request_id),
            )
        if reply.status == "incomplete":
            return ModelStep(
                status="incomplete",
                request_id=reply.request_id,
                incomplete_reason=reply.incomplete_reason or "provider_incomplete",
                usage=ModelUsage.model_validate(reply.usage),
                replay_items=tuple(reply.output_items),
            )
        calls: list[ModelFunctionCall] = []
        try:
            for index, call in enumerate(reply.tool_calls, start=1):
                normalized = _normalize_tool_call(call, fallback_call_id=f"call_{index}")
                calls.append(ModelFunctionCall.model_validate(normalized))
        except ValidationError as exc:
            raise InvalidModelOutput(raw_output=reply.tool_calls) from exc
        sent_outputs = [
            {
                "type": "function_call_output",
                "call_id": output.call_id,
                "output": json.dumps(output.result, ensure_ascii=False, separators=(",", ":")),
            }
            for output in step_input.tool_outputs
        ]
        self._replay_items = replay + sent_outputs + [dict(item) for item in reply.output_items]
        self._pending_call_ids = {call.call_id for call in calls}
        return ModelStep(
            status="completed",
            function_calls=tuple(calls),
            output_text=reply.text or None,
            request_id=reply.request_id,
            usage=ModelUsage.model_validate(reply.usage),
            replay_items=tuple(reply.output_items),
        )

    def decide(
        self,
        request: TurnRequest,
        context: Mapping[str, Any],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
        must_finalize: bool = False,
    ) -> Decision:
        research_state = context.get("research_state", {})
        observations = research_state.get("observations", []) if isinstance(research_state, Mapping) else []
        attachment_refs: list[str] = []
        for observation in observations if isinstance(observations, list) else []:
            if isinstance(observation, Mapping) and isinstance(observation.get("attachment_refs"), list):
                attachment_refs.extend(item for item in observation["attachment_refs"] if isinstance(item, str))
        images = self.attachments_for(list(dict.fromkeys(attachment_refs)))
        system_prompt = RESEARCH_DECISION_PROMPT
        if must_finalize:
            system_prompt = f"{system_prompt}\n\n{FINALIZE_PROMPT}"
        reply = self.transport.complete(
            system_prompt=system_prompt,
            user_prompt=decision_prompt(request, dict(context), must_finalize=must_finalize),
            schema_name="research_decision",
            schema=_DECISION_SCHEMA,
            tools=[] if must_finalize else [dict(item) for item in tools],
            images=images,
            retry_callback=self._retry_callback,
        )
        if reply.tool_calls:
            try:
                calls = [
                    ToolCall.model_validate(
                        _normalize_tool_call(item, fallback_call_id=f"call_{index}")
                    )
                    for index, item in enumerate(reply.tool_calls, start=1)
                ]
            except ValidationError as exc:
                raise InvalidModelOutput(raw_output=reply.tool_calls) from exc
            try:
                return Decision(action="tool", tool_calls=calls)
            except ValidationError as exc:
                raise InvalidModelOutput(raw_output=reply.tool_calls) from exc
        data = reply.parsed
        if not isinstance(data, Mapping):
            raise InvalidModelOutput(raw_output=data)
        try:
            return Decision.model_validate(_normalize_decision_payload(data))
        except ValidationError as exc:
            raise InvalidModelOutput(raw_output=data) from exc

    def repair_structured_output(self, operation: str, raw_output: object) -> Decision:
        reply = self.transport.complete(
            system_prompt="Repair one invalid research decision.",
            user_prompt=repair_prompt(operation, raw_output),
            schema_name="research_decision_repair",
            schema=_DECISION_SCHEMA,
            retry_callback=self._retry_callback,
        )
        if not isinstance(reply.parsed, Mapping):
            raise InvalidModelOutput()
        try:
            return Decision.model_validate(_normalize_decision_payload(reply.parsed))
        except ValidationError as exc:
            raise InvalidModelOutput() from exc


class ModelAdapter:
    def __init__(
        self,
        profile: ModelProfile,
        api_key: str,
        *,
        client: Any | None = None,
        timeout_seconds: float = 120,
        retry_attempts: int = 5,
        max_retries: int | None = None,
        retry_backoff_seconds: float = 1.0,
    ):
        self.profile = profile
        self.transport = OpenAITransport(
            profile,
            api_key,
            client=client,
            timeout_seconds=timeout_seconds,
            max_retries=retry_attempts if max_retries is None else max_retries,
            retry_backoff_seconds=retry_backoff_seconds,
            event_callback=lambda event_type, payload: record_agent_event(event_type, payload=dict(payload)),
        )

    def new_session(self) -> ModelTurnSession:
        return ModelTurnSession(self.transport, self.profile)

    def resolve_context(
        self,
        *,
        conversation_id: str,
        question: str,
        documents: Sequence[DocumentSummary],
        history: Sequence[RecentTurn],
    ) -> ResolvedTurnContext:
        fallback = fallback_resolve_context(question, documents, history)
        scope_key = json.dumps(
            [
                conversation_id,
                [
                    [item.doc_id, item.document_revision]
                    for item in documents
                ],
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(scope_key.encode("utf-8")).hexdigest()[:24]
        reply = self.transport.complete(
            system_prompt=CONTEXT_RESOLUTION_PROMPT,
            user_prompt=context_resolution_payload(question, documents, history),
            schema_name="resolved_turn_context",
            schema=CONTEXT_RESOLUTION_SCHEMA,
            prompt_cache_key=(
                f"context-resolution.v1:{self.profile.model}:"
                f"{self.profile.prompt_version}:{digest}"
            ),
            max_retries_override=0,
        )
        if not isinstance(reply.parsed, Mapping):
            raise InvalidModelOutput("The model returned an invalid context resolution.")
        try:
            return validate_resolved_context(
                reply.parsed,
                question=question,
                documents=documents,
                history=history,
                fallback=fallback,
            )
        except (TypeError, ValueError, ValidationError) as exc:
            raise InvalidModelOutput(
                "The model returned an invalid context resolution.",
                raw_output=reply.parsed,
            ) from exc


__all__ = [
    "InvalidModelOutput",
    "ModelAdapter",
    "ModelTurnSession",
    "ProviderError",
    "_DECISION_SCHEMA",
    "_FINAL_ANSWER_SCHEMA",
]

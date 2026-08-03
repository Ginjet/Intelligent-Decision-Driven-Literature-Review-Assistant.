"""Project-owned semantic model contract over Responses or explicit Chat."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from ..config import ModelProfile
from ..domain import TurnRequest
from ..ports import RetryCallback
from ..research.contracts import Clarification, Decision, QueryPlan
from ..research.prompts import decision_prompt, planning_prompt, repair_prompt
from .openai_transport import OpenAITransport, ProviderError


class InvalidModelOutput(RuntimeError):
    def __init__(self, message: str = "The model returned invalid structured output."):
        super().__init__(message)
        self.code = "invalid_model_output"
        self.public_message = message
        self.retryable = True


_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["plan", "clarify"]},
        "standalone_query": {"type": "string"},
        "required_aspects": {"type": "array", "items": {"type": "string"}},
        "preserved_terms": {"type": "array", "items": {"type": "string"}},
        "subqueries": {"type": "array", "items": {"type": "string"}},
        "lexical_sensitive": {"type": "boolean"},
        "visual_intent": {"type": "boolean"},
        "question": {"type": "string"},
    },
    # Responses strict JSON Schema requires every declared property to be
    # required. Clarification-only fields are still returned with empty values
    # when the model chooses a plan.
    "required": [
        "kind",
        "standalone_query",
        "required_aspects",
        "preserved_terms",
        "subqueries",
        "lexical_sensitive",
        "visual_intent",
        "question",
    ],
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
                    "arguments": {
                        "type": "string",
                        "description": "A JSON object encoded as a string.",
                    },
                },
                "required": ["call_id", "name", "arguments"],
                "additionalProperties": False,
            },
        },
        "final_answer": {
            "type": "object",
            "properties": {
                "present": {"type": "boolean"},
                "status": {
                    "type": "string",
                    "enum": ["answered", "insufficient_evidence"],
                },
                "answer_blocks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "evidence_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "claim_type": {
                                "type": "string",
                                "enum": ["direct", "inference"],
                            },
                        },
                        "required": ["text", "evidence_ids", "claim_type"],
                        "additionalProperties": False,
                    },
                },
                "limitations": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "covered_aspects": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "missing_aspects": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "unresolved_conflicts": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": [
                "present",
                "status",
                "answer_blocks",
                "limitations",
                "covered_aspects",
                "missing_aspects",
                "unresolved_conflicts",
            ],
            "additionalProperties": False,
        },
        "clarification": {
            "type": "object",
            "properties": {
                "present": {"type": "boolean"},
                "question": {"type": "string"},
            },
            "required": ["present", "question"],
            "additionalProperties": False,
        },
    },
    "required": ["action", "tool_calls", "final_answer", "clarification"],
    "additionalProperties": False,
}


def _json_object(value: object) -> object:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return value
        return parsed if isinstance(parsed, Mapping) else value
    return value


def _normalize_decision_payload(value: object) -> object:
    if not isinstance(value, Mapping):
        return value
    clean = dict(value)
    raw_tool_calls = clean.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        normalized_calls: list[object] = []
        for raw_call in raw_tool_calls:
            if not isinstance(raw_call, Mapping):
                normalized_calls.append(raw_call)
                continue
            call = dict(raw_call)
            if "arguments" in call:
                call["arguments"] = _json_object(call["arguments"])
            normalized_calls.append(call)
        clean["tool_calls"] = normalized_calls

    for field in ("final_answer", "clarification"):
        raw_value = clean.get(field)
        if not isinstance(raw_value, Mapping):
            continue
        nested = dict(raw_value)
        present = nested.get("present")
        if present is False:
            clean[field] = None
        elif present is True:
            nested.pop("present", None)
            clean[field] = nested
    return clean


class ModelTurnSession:
    def __init__(self, transport: OpenAITransport, profile: ModelProfile):
        self.transport = transport
        self.profile = profile
        self.vision = profile.vision
        self._attachments: dict[str, dict[str, str]] = {}
        self._replay: list[dict[str, Any]] = []
        self._retry_callback: RetryCallback | None = None

    def __enter__(self) -> "ModelTurnSession":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._attachments.clear()
        self._replay.clear()

    def set_retry_callback(self, callback: RetryCallback | None) -> None:
        self._retry_callback = callback

    def add_attachment(self, attachment_ref: str, media_type: str, data_base64: str) -> None:
        if not self.vision or not media_type.startswith("image/") or not data_base64:
            raise InvalidModelOutput("The active model profile cannot accept this image.")
        self._attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def attachments_for(self, refs: list[str]) -> list[dict[str, str]]:
        values: list[dict[str, str]] = []
        for ref in refs:
            if ref in self._attachments:
                values.append(dict(self._attachments[ref]))
        return values

    def plan_or_clarify(self, request: TurnRequest) -> QueryPlan | Clarification:
        reply = self.transport.complete(system_prompt="You are the planning operation of an evidence research Agent.", user_prompt=planning_prompt(request), schema_name="query_plan", schema=_PLAN_SCHEMA, retry_callback=self._retry_callback)
        data = reply.parsed
        if not isinstance(data, Mapping):
            raise InvalidModelOutput()
        try:
            clean = dict(data)
            kind = clean.pop("kind", None)
            if kind == "clarify":
                return Clarification.model_validate({"question": clean.get("question", "")})
            return QueryPlan.model_validate(
                {
                    key: clean[key]
                    for key in (
                        "standalone_query",
                        "required_aspects",
                        "preserved_terms",
                        "subqueries",
                        "lexical_sensitive",
                        "visual_intent",
                    )
                    if key in clean
                }
            )
        except ValidationError as exc:
            raise InvalidModelOutput() from exc

    def decide(self, request: TurnRequest, context: Mapping[str, Any], *, must_finalize: bool = False) -> Decision:
        images: list[dict[str, str]] = []
        for observation in context.get("observations", []) or []:
            if isinstance(observation, Mapping):
                refs = observation.get("attachment_refs", [])
                if isinstance(refs, list):
                    images.extend(self.attachments_for([item for item in refs if isinstance(item, str)]))
        reply = self.transport.complete(system_prompt="You are the sole decision operation of an evidence research Agent.", user_prompt=decision_prompt(request, dict(context), must_finalize=must_finalize), schema_name="research_decision", schema=_DECISION_SCHEMA, tools=context.get("tools") if isinstance(context.get("tools"), list) else [], images=images, retry_callback=self._retry_callback)
        data = _normalize_decision_payload(reply.parsed)
        if not isinstance(data, Mapping):
            raise InvalidModelOutput()
        try:
            return Decision.model_validate(data)
        except ValidationError as exc:
            raise InvalidModelOutput() from exc

    def repair_structured_output(self, operation: str, raw_output: object) -> QueryPlan | Clarification | Decision:
        reply = self.transport.complete(system_prompt="Repair one invalid structured model output.", user_prompt=repair_prompt(operation, raw_output), schema_name=operation, schema=_DECISION_SCHEMA if operation == "decision" else _PLAN_SCHEMA, retry_callback=self._retry_callback)
        parsed = _normalize_decision_payload(reply.parsed) if operation == "decision" else reply.parsed
        if not isinstance(parsed, Mapping):
            raise InvalidModelOutput()
        try:
            if operation == "decision":
                return Decision.model_validate(parsed)
            clean = dict(parsed)
            kind = clean.pop("kind", None)
            if kind == "clarify":
                return Clarification.model_validate(clean)
            return QueryPlan.model_validate(clean)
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
        retry_attempts: int = 3,
        retry_backoff_seconds: float = 1.0,
    ):
        self.profile = profile
        self.transport = OpenAITransport(
            profile,
            api_key,
            client=client,
            timeout_seconds=timeout_seconds,
            retry_attempts=retry_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
        )

    def new_session(self) -> ModelTurnSession:
        return ModelTurnSession(self.transport, self.profile)


__all__ = ["InvalidModelOutput", "ModelAdapter", "ModelTurnSession", "ProviderError"]

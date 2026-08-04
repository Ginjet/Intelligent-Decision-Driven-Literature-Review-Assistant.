"""Project-owned semantic model contract over Responses or explicit Chat."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from ..config import ModelProfile
from ..domain import TurnRequest
from ..ports import RetryCallback
from ..research.contracts import (
    Clarification,
    Decision,
    FinalAnswer,
    QueryPlan,
    ToolCall,
)
from ..research.prompts import (
    FINALIZE_PROMPT,
    QUERY_PLANNER_PROMPT,
    RESEARCH_DECISION_PROMPT,
    decision_prompt,
    planning_prompt,
    repair_prompt,
)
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


_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["plan", "clarify"]},
        "standalone_query": {"type": "string"},
        "required_aspects": {"type": "array", "items": {"type": "string"}},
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
        "visual_intent",
        "question",
    ],
    "additionalProperties": False,
}

_FINAL_ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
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
        "missing_aspects": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["status", "answer_blocks", "limitations", "missing_aspects"],
    "additionalProperties": False,
}


class ModelTurnSession:
    def __init__(self, transport: OpenAITransport, profile: ModelProfile):
        self.transport = transport
        self.profile = profile
        self.vision = profile.vision
        self._attachments: dict[str, dict[str, str]] = {}
        self._retry_callback: RetryCallback | None = None

    def __enter__(self) -> "ModelTurnSession":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._attachments.clear()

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
        reply = self.transport.complete(system_prompt=QUERY_PLANNER_PROMPT, user_prompt=planning_prompt(request), schema_name="query_plan", schema=_PLAN_SCHEMA, retry_callback=self._retry_callback)
        data = reply.parsed
        if not isinstance(data, Mapping):
            raise InvalidModelOutput(raw_output=data)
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
                        "visual_intent",
                    )
                    if key in clean
                }
            )
        except ValidationError as exc:
            raise InvalidModelOutput(raw_output=data) from exc

    def decide(
        self,
        request: TurnRequest,
        context: Mapping[str, Any],
        *,
        tools: Sequence[Mapping[str, Any]] = (),
        must_finalize: bool = False,
    ) -> Decision:
        images: list[dict[str, str]] = []
        for observation in context.get("observations", []) or []:
            if isinstance(observation, Mapping):
                refs = observation.get("attachment_refs", [])
                if isinstance(refs, list):
                    images.extend(self.attachments_for([item for item in refs if isinstance(item, str)]))
        system_prompt = RESEARCH_DECISION_PROMPT
        if must_finalize:
            system_prompt = f"{system_prompt}\n\n{FINALIZE_PROMPT}"
        reply = self.transport.complete(
            system_prompt=system_prompt,
            user_prompt=decision_prompt(request, dict(context), must_finalize=must_finalize),
            schema_name="final_answer",
            schema=_FINAL_ANSWER_SCHEMA,
            tools=[] if must_finalize else [dict(item) for item in tools],
            images=images,
            retry_callback=self._retry_callback,
        )
        if reply.tool_calls:
            try:
                calls = [ToolCall.model_validate(item) for item in reply.tool_calls]
            except ValidationError as exc:
                raise InvalidModelOutput(raw_output=reply.tool_calls) from exc
            return Decision(action="tool", tool_calls=calls)
        data = reply.parsed
        if not isinstance(data, Mapping):
            raise InvalidModelOutput(raw_output=data)
        try:
            return Decision(
                action="answer",
                final_answer=FinalAnswer.model_validate(data),
            )
        except ValidationError as exc:
            raise InvalidModelOutput(raw_output=data) from exc

    def repair_structured_output(self, operation: str, raw_output: object) -> QueryPlan | Clarification | Decision:
        schema = _FINAL_ANSWER_SCHEMA if operation == "decision" else _PLAN_SCHEMA
        reply = self.transport.complete(system_prompt="Repair one invalid structured model output.", user_prompt=repair_prompt(operation, raw_output), schema_name=operation, schema=schema, retry_callback=self._retry_callback)
        parsed = reply.parsed
        if not isinstance(parsed, Mapping):
            raise InvalidModelOutput()
        try:
            if operation == "decision":
                return Decision(
                    action="answer",
                    final_answer=FinalAnswer.model_validate(parsed),
                )
            clean = dict(parsed)
            kind = clean.pop("kind", None)
            if kind == "clarify":
                return Clarification.model_validate(
                    {"question": clean.get("question", "")}
                )
            return QueryPlan.model_validate(
                {
                    key: clean[key]
                    for key in (
                        "standalone_query",
                        "required_aspects",
                        "visual_intent",
                    )
                    if key in clean
                }
            )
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

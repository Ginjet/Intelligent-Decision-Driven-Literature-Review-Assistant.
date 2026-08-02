"""OpenAI-compatible Chat Completions adapter with strict local replay."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ValidationError

from .config import ModelSettings
from .contracts import FinalAnswer, ImageInput, QueryPlan, ToolCall
from .prompts import FINALIZE_PROMPT, QUERY_PLANNER_PROMPT, REACT_PROMPT


class ModelSchemaError(ValueError):
    """Raised when a model result violates the local Agent contract."""


class ChatCompletionsTransport(Protocol):
    def create(self, **request: object) -> object:
        raise RuntimeError("Protocol method")


class OpenAIChatCompletionsTransport:
    def __init__(self, settings: ModelSettings) -> None:
        from openai import OpenAI

        self.client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=0,
        )

    def create(self, **request: object) -> object:
        return self.client.chat.completions.create(**request)


@dataclass(frozen=True, slots=True)
class ModelTurn:
    tool_calls: tuple[ToolCall, ...]
    final_answer: FinalAnswer | None
    output_items: tuple[dict[str, object], ...]
    input_tokens: int | None
    output_tokens: int | None


_ENCRYPTED_REASONING_KEYS = {
    "encrypted_content",
    "reasoning_encrypted_content",
}


def _normalized_json(value: object, *, strip_encrypted: bool = False) -> object:
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            value = dump(mode="json")
        except TypeError:
            value = dump()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ModelSchemaError("Model objects require string keys")
            if strip_encrypted and key.lower() in _ENCRYPTED_REASONING_KEYS:
                continue
            result[key] = _normalized_json(item, strip_encrypted=strip_encrypted)
        return result
    if isinstance(value, (list, tuple)):
        return [
            _normalized_json(item, strip_encrypted=strip_encrypted)
            for item in value
        ]
    raise ModelSchemaError(
        f"Model value is not JSON-compatible: {type(value).__name__}"
    )


def _object(value: object, context: str) -> dict[str, object]:
    if not isinstance(value, dict) and not callable(getattr(value, "model_dump", None)):
        raise ModelSchemaError(f"{context} must be an object")
    normalized = _normalized_json(value)
    if not isinstance(normalized, dict):
        raise ModelSchemaError(f"{context} must be an object")
    return normalized


def _safe_output_item(value: object) -> dict[str, object]:
    normalized = _normalized_json(value, strip_encrypted=True)
    if not isinstance(normalized, dict):
        raise ModelSchemaError("Model output items must be objects")
    return normalized


def _is_empty_output_message(item: dict[str, object]) -> bool:
    """Identify content-free messages emitted beside bridged tool calls."""

    if item.get("type") != "message":
        return False
    content = item.get("content")
    if not isinstance(content, list):
        return False
    if not content:
        return True
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "output_text":
            return False
        text = part.get("text")
        if text is not None and (not isinstance(text, str) or text.strip()):
            return False
    return True


def _token_count(value: object, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ModelSchemaError(f"Model usage {field} must be a non-negative integer")
    return value


def _strict_schema_value(value: object) -> object:
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ModelSchemaError("JSON Schema keys must be strings")
            if key == "default":
                continue
            result[key] = _strict_schema_value(item)
        properties = result.get("properties")
        if isinstance(properties, dict):
            result["required"] = list(properties)
            result["additionalProperties"] = False
        elif result.get("type") == "object":
            result["properties"] = {}
            result["required"] = []
            result["additionalProperties"] = False
        return result
    if isinstance(value, list):
        return [_strict_schema_value(item) for item in value]
    return value


def _strict_json_schema(model: type[BaseModel]) -> dict[str, object]:
    schema = _strict_schema_value(model.model_json_schema())
    if not isinstance(schema, dict):  # pragma: no cover - Pydantic contract
        raise ModelSchemaError("Pydantic JSON Schema must be an object")
    return schema


def _response_format(
    model: type[BaseModel], name: str, structured_output: str
) -> dict[str, object]:
    if structured_output == "json_object":
        return {"type": "json_object"}
    return {
        "type": "json_schema",
        "json_schema": {
            "name": name,
            "schema": _strict_json_schema(model),
            "strict": True,
        },
    }


def _input_text(text: str) -> dict[str, object]:
    return {
        "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }


def _chat_tool_spec(value: object) -> dict[str, object]:
    tool = _object(value, "tool specification")
    if tool.get("type") != "function":
        raise ModelSchemaError("Only function tools are supported")
    function = {
        key: tool[key]
        for key in ("name", "description", "parameters", "strict")
        if key in tool
    }
    parameters = function.get("parameters")
    if parameters is not None:
        if not isinstance(parameters, Mapping):
            raise ModelSchemaError("Tool parameters must be a JSON Schema object")
        function["parameters"] = _strict_schema_value(parameters)
    return {"type": "function", "function": function}


def _chat_content(value: object, *, context: str) -> object:
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise ModelSchemaError(f"{context} content must be text or a list")
    result: list[dict[str, object]] = []
    for raw_part in value:
        part = _object(raw_part, f"{context} content item")
        part_type = part.get("type")
        if part_type in {"input_text", "output_text"}:
            text = part.get("text")
            if not isinstance(text, str):
                raise ModelSchemaError(f"{context} text must be a string")
            result.append({"type": "text", "text": text})
        elif part_type == "input_image":
            image_url = part.get("image_url")
            if not isinstance(image_url, str) or not image_url:
                raise ModelSchemaError(f"{context} image_url must be a string")
            result.append({"type": "image_url", "image_url": {"url": image_url}})
        else:
            raise ModelSchemaError(f"{context} contains an unsupported content type")
    return result


def _chat_messages(
    input_items: Sequence[dict[str, object]], instructions: str
) -> list[dict[str, object]]:
    messages: list[dict[str, object]] = [
        {"role": "system", "content": instructions}
    ]
    pending_calls: list[dict[str, object]] = []

    def flush_calls() -> None:
        if pending_calls:
            messages.append(
                {"role": "assistant", "content": None, "tool_calls": list(pending_calls)}
            )
            pending_calls.clear()

    for raw_item in input_items:
        item = _object(raw_item, "Agent replay item")
        item_type = item.get("type")
        if item_type == "function_call":
            call_id = item.get("call_id")
            name = item.get("name")
            arguments = item.get("arguments")
            if not all(isinstance(value, str) and value for value in (call_id, name)):
                raise ModelSchemaError("Replay function calls require IDs and names")
            if not isinstance(arguments, str):
                arguments = json.dumps(
                    _normalized_json(arguments),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            pending_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }
            )
            continue

        flush_calls()
        if item_type == "function_call_output":
            call_id = item.get("call_id")
            output = item.get("output")
            if not isinstance(call_id, str) or not call_id:
                raise ModelSchemaError("Tool replay requires a call_id")
            if not isinstance(output, str):
                raise ModelSchemaError("Tool replay output must be a string")
            messages.append(
                {"role": "tool", "tool_call_id": call_id, "content": output}
            )
            continue
        if item_type == "message":
            messages.append(
                {
                    "role": "assistant",
                    "content": _chat_content(item.get("content"), context="Assistant"),
                }
            )
            continue
        role = item.get("role")
        if role not in {"user", "assistant", "system"}:
            raise ModelSchemaError("Replay messages require a supported role")
        messages.append(
            {
                "role": role,
                "content": _chat_content(item.get("content"), context=str(role)),
            }
        )
    flush_calls()
    return messages


def _chat_output_items(message: Mapping[str, object]) -> tuple[dict[str, object], ...]:
    output: list[dict[str, object]] = []
    raw_calls = message.get("tool_calls")
    if raw_calls is not None:
        if not isinstance(raw_calls, list):
            raise ModelSchemaError("Chat Completions tool_calls must be a list")
        for raw_call in raw_calls:
            call = _object(raw_call, "Chat Completions tool call")
            function = _object(call.get("function"), "Chat Completions function")
            output.append(
                {
                    "type": "function_call",
                    "name": function.get("name"),
                    "call_id": call.get("id"),
                    "arguments": function.get("arguments"),
                }
            )
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        output.append(
            {
                "type": "message",
                "content": [{"type": "output_text", "text": content}],
            }
        )
    elif content is not None and content != "":
        raise ModelSchemaError("Chat Completions message content must be text")
    return tuple(_safe_output_item(item) for item in output)


class OpenAIChatModelClient:
    def __init__(
        self,
        settings: ModelSettings,
        *,
        transport: ChatCompletionsTransport | None = None,
    ) -> None:
        if not isinstance(settings, ModelSettings):
            raise TypeError("settings must be ModelSettings")
        if settings.wire_api != "chat_completions":
            raise ValueError("settings.wire_api must be 'chat_completions'")
        self.settings = settings
        self.transport = transport or OpenAIChatCompletionsTransport(settings)

    def _request(
        self,
        input_items: Sequence[dict[str, object]],
        *,
        instructions: str,
        output_model: type[BaseModel],
        output_name: str,
        tools: Sequence[dict[str, object]] | None = None,
    ) -> tuple[
        tuple[dict[str, object], ...],
        int | None,
        int | None,
    ]:
        request_instructions = instructions
        if self.settings.structured_output == "json_object":
            schema = json.dumps(
                _strict_json_schema(output_model),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            request_instructions = (
                f"{instructions}\n\n"
                f"The JSON object must satisfy this JSON Schema: {schema}"
            )
        request: dict[str, object] = {
            "model": self.settings.model,
            "messages": _chat_messages(input_items, request_instructions),
            "response_format": _response_format(
                output_model,
                output_name,
                self.settings.structured_output,
            ),
            "stream": False,
        }
        if self.settings.store:
            request["store"] = True
        if self.settings.reasoning_effort is not None:
            request["reasoning_effort"] = self.settings.reasoning_effort
        if self.settings.thinking is not None:
            request["extra_body"] = {"thinking": {"type": self.settings.thinking}}
        if tools is not None:
            if tools and not self.settings.tool_calling:
                raise ModelSchemaError(
                    "Model configuration does not allow function tools"
                )
            request["tools"] = [_chat_tool_spec(tool) for tool in tools]
            # This only allows the provider to return multiple calls. The
            # orchestrator still executes them one at a time in model order.
            request["parallel_tool_calls"] = True

        raw = self.transport.create(**request)
        response = _object(raw, "Chat Completions result")
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ModelSchemaError("Chat Completions result requires one choice")
        choice = _object(choices[0], "Chat Completions choice")
        message = _object(choice.get("message"), "Chat Completions message")
        output_items = _chat_output_items(message)
        if not output_items:
            raise ModelSchemaError("Chat Completions result contains no usable output")
        usage_value = response.get("usage")
        if usage_value is None:
            usage: dict[str, object] = {}
        else:
            usage = _object(usage_value, "Chat Completions usage")
        return (
            output_items,
            _token_count(usage.get("prompt_tokens"), "prompt_tokens"),
            _token_count(usage.get("completion_tokens"), "completion_tokens"),
        )

    @staticmethod
    def _output_texts(
        output_items: Sequence[dict[str, object]],
    ) -> list[str]:
        texts: list[str] = []
        for item in output_items:
            if item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                raise ModelSchemaError("Model message content must be a list")
            for part in content:
                value = _object(part, "Model message content item")
                if value.get("type") != "output_text":
                    continue
                text = value.get("text")
                # Some compatible services emit a placeholder output_text
                # with null text alongside a valid function call.
                if text is None:
                    continue
                if not isinstance(text, str):
                    raise ModelSchemaError("Model output_text must be non-empty")
                if not text.strip():
                    continue
                texts.append(text)
        return texts

    @staticmethod
    def _tool_calls(
        output_items: Sequence[dict[str, object]],
    ) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []
        for item in output_items:
            if item.get("type") != "function_call":
                continue
            name = item.get("name")
            call_id = item.get("call_id")
            raw_arguments = item.get("arguments")
            if not isinstance(name, str) or not name.strip():
                raise ModelSchemaError("Function call name must be non-empty")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ModelSchemaError("Function call call_id must be non-empty")
            if isinstance(raw_arguments, str):
                try:
                    arguments = json.loads(raw_arguments)
                except json.JSONDecodeError as exc:
                    raise ModelSchemaError(
                        "Function call arguments must be valid JSON"
                    ) from exc
            else:
                arguments = _normalized_json(raw_arguments)
            if not isinstance(arguments, dict):
                raise ModelSchemaError("Function call arguments must be an object")
            try:
                calls.append(
                    ToolCall(call_id=call_id, name=name, arguments=arguments)
                )
            except ValidationError as exc:
                raise ModelSchemaError("Function call violates the tool contract") from exc
        return tuple(calls)

    @staticmethod
    def _parse_text(
        text: str,
        model: type[BaseModel],
        context: str,
        *,
        wrapper_key: str | None = None,
    ) -> BaseModel:
        try:
            return model.model_validate_json(text)
        except (ValidationError, ValueError) as exc:
            if wrapper_key is None:
                raise ModelSchemaError(f"{context} violates its JSON schema") from exc
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                raise ModelSchemaError(f"{context} violates its JSON schema") from exc
            wrapped = decoded.get(wrapper_key) if isinstance(decoded, dict) else None
            if not isinstance(wrapped, dict):
                raise ModelSchemaError(f"{context} violates its JSON schema") from exc
            try:
                return model.model_validate(wrapped)
            except ValidationError:
                raise ModelSchemaError(f"{context} violates its JSON schema") from exc

    def plan_question(self, question: str) -> QueryPlan:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question must be non-empty")
        output_items, _input_tokens, _output_tokens = self._request(
            [_input_text(question.strip())],
            instructions=QUERY_PLANNER_PROMPT,
            output_model=QueryPlan,
            output_name="query_plan",
        )
        texts = self._output_texts(output_items)
        if self._tool_calls(output_items) or len(texts) != 1:
            raise ModelSchemaError(
                "Query planning requires exactly one structured output text"
            )
        plan = self._parse_text(
            texts[0],
            QueryPlan,
            "QueryPlan",
            wrapper_key=(
                "query_plan"
                if self.settings.structured_output == "json_object"
                else None
            ),
        )
        if not isinstance(plan, QueryPlan):  # pragma: no cover - typed above
            raise ModelSchemaError("QueryPlan parsing returned an invalid model")
        return plan

    def repair_plan(self, question: str, error: str) -> QueryPlan:
        repair = (
            f"The previous QueryPlan was invalid: {error}\n"
            "Return one corrected QueryPlan for this question:\n"
            f"{question}"
        )
        output_items, _input_tokens, _output_tokens = self._request(
            [_input_text(repair)],
            instructions=QUERY_PLANNER_PROMPT,
            output_model=QueryPlan,
            output_name="query_plan",
        )
        texts = self._output_texts(output_items)
        if self._tool_calls(output_items) or len(texts) != 1:
            raise ModelSchemaError(
                "QueryPlan repair requires exactly one structured output text"
            )
        plan = self._parse_text(
            texts[0],
            QueryPlan,
            "QueryPlan",
            wrapper_key=(
                "query_plan"
                if self.settings.structured_output == "json_object"
                else None
            ),
        )
        if not isinstance(plan, QueryPlan):  # pragma: no cover - typed above
            raise ModelSchemaError("QueryPlan parsing returned an invalid model")
        return plan

    def _decide(
        self,
        replay: Sequence[dict[str, object]],
        tools: Sequence[dict[str, object]],
        *,
        instructions: str,
    ) -> ModelTurn:
        output_items, input_tokens, output_tokens = self._request(
            replay,
            instructions=instructions,
            output_model=FinalAnswer,
            output_name="final_answer",
            tools=tools,
        )
        calls = self._tool_calls(output_items)
        texts = self._output_texts(output_items)
        if calls:
            if texts:
                raise ModelSchemaError(
                    "A model turn cannot contain both function calls and final text"
                )
            return ModelTurn(
                tool_calls=calls,
                final_answer=None,
                output_items=output_items,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        if len(texts) != 1:
            raise ModelSchemaError(
                "A final model turn requires exactly one structured output text"
            )
        answer = self._parse_text(
            texts[0],
            FinalAnswer,
            "FinalAnswer",
            wrapper_key=(
                "final_answer"
                if self.settings.structured_output == "json_object"
                else None
            ),
        )
        if not isinstance(answer, FinalAnswer):  # pragma: no cover - typed above
            raise ModelSchemaError("FinalAnswer parsing returned an invalid model")
        return ModelTurn(
            tool_calls=(),
            final_answer=answer,
            output_items=output_items,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def decide(
        self,
        replay: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> ModelTurn:
        return self._decide(replay, tools, instructions=REACT_PROMPT)

    def repair_turn(
        self,
        error: str,
        replay: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> ModelTurn:
        repair_replay = list(replay)
        repair_replay.append(
            _input_text(
                "The previous model turn violated the schema. Correct it once. "
                f"Error: {error}"
            )
        )
        return self._decide(repair_replay, tools, instructions=REACT_PROMPT)

    def repair_answer(
        self,
        error: str,
        replay: list[dict[str, object]],
        observations: list[dict[str, object]],
    ) -> ModelTurn:
        repair_replay = list(replay)
        repair_replay.append(
            _input_text(
                json.dumps(
                    {
                        "instruction": "Correct the final answer once.",
                        "validation_error": error,
                        "allowed_observations": observations,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        )
        turn = self._decide(repair_replay, [], instructions=FINALIZE_PROMPT)
        if turn.tool_calls:
            raise ModelSchemaError("Answer repair must not call a tool")
        return turn

    def forced_finalize(self, replay: list[dict[str, object]]) -> ModelTurn:
        turn = self._decide(replay, [], instructions=FINALIZE_PROMPT)
        if turn.tool_calls:
            raise ModelSchemaError("Forced finalization must not call a tool")
        return turn

    def initial_replay(
        self,
        question: str,
        query_plan: QueryPlan,
        bootstrap: object,
    ) -> list[dict[str, object]]:
        if not isinstance(query_plan, QueryPlan):
            raise TypeError("query_plan must be a QueryPlan")
        bootstrap_value = getattr(bootstrap, "payload", bootstrap)
        context = {
            "question": question,
            "query_plan": query_plan.model_dump(),
            "bootstrap_observation": _normalized_json(bootstrap_value),
        }
        return [
            _input_text(
                json.dumps(
                    context,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        ]

    @staticmethod
    def append_model_output(
        replay: list[dict[str, object]],
        output_items: Iterable[dict[str, object]],
    ) -> None:
        for item in output_items:
            normalized = _safe_output_item(item)
            if _is_empty_output_message(normalized):
                continue
            replay.append(normalized)

    @staticmethod
    def append_tool_result(
        replay: list[dict[str, object]],
        *,
        call_id: str,
        payload: dict[str, object],
        images: Sequence[ImageInput | dict[str, object]],
    ) -> None:
        OpenAIChatModelClient.append_tool_results(
            replay,
            [
                {
                    "call_id": call_id,
                    "payload": payload,
                    "images": images,
                }
            ],
        )

    @staticmethod
    def append_tool_results(
        replay: list[dict[str, object]],
        results: Sequence[Mapping[str, object]],
    ) -> None:
        """Append a complete tool turn without splitting tool outputs by images."""

        normalized_results: list[tuple[str, dict[str, object], list[ImageInput]]] = []
        seen_call_ids: set[str] = set()
        for result in results:
            call_id = result.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError("call_id must be non-empty")
            if call_id in seen_call_ids:
                raise ModelSchemaError("Tool replay call IDs must be unique")
            seen_call_ids.add(call_id)
            payload = _object(result.get("payload"), "tool result payload")
            if _contains_key(payload, "data_base64"):
                raise ModelSchemaError("Tool replay payload must not contain image base64")
            raw_images = result.get("images", [])
            if not isinstance(raw_images, Sequence) or isinstance(
                raw_images, (str, bytes, bytearray)
            ):
                raise ModelSchemaError("Tool replay images must be a sequence")
            normalized_images = [
                image if isinstance(image, ImageInput) else ImageInput.model_validate(image)
                for image in raw_images
            ]
            for image in normalized_images:
                try:
                    base64.b64decode(image.data_base64, validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise ModelSchemaError("Image attachment contains invalid base64") from exc
            normalized_results.append((call_id, payload, normalized_images))

        for call_id, payload, _images in normalized_results:
            replay.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(
                        payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                }
            )

        for _call_id, _payload, images in normalized_results:
            if not images:
                continue
            observation_ids = [image.observation_id for image in images]
            content: list[dict[str, object]] = [
                {
                    "type": "input_text",
                    "text": (
                        "Visual observation attachments. Decide whether they support the "
                        "answer, then use only selected observation IDs in final "
                        "evidence_ids: "
                        + ", ".join(observation_ids)
                    ),
                }
            ]
            content.extend(
                {
                    "type": "input_image",
                    "image_url": f"data:{image.media_type};base64,{image.data_base64}",
                }
                for image in images
            )
            replay.append({"role": "user", "content": content})


def _contains_key(value: object, target: str) -> bool:
    if isinstance(value, Mapping):
        return any(
            (isinstance(key, str) and key.lower() == target)
            or _contains_key(item, target)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_key(item, target) for item in value)
    return False


__all__ = [
    "ChatCompletionsTransport",
    "ModelSchemaError",
    "ModelTurn",
    "OpenAIChatCompletionsTransport",
    "OpenAIChatModelClient",
]

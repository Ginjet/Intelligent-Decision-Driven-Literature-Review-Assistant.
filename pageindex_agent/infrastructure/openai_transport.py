"""Provider-specific wire projection kept outside Research and Application."""

from __future__ import annotations

import json
from dataclasses import dataclass
import time
from typing import Any

from openai import OpenAI

from ..config import ModelProfile
from ..ports import RetryCallback


class ProviderError(RuntimeError):
    def __init__(self, message: str = "The model provider is unavailable."):
        super().__init__(message)
        self.code = "provider_unavailable"
        self.public_message = message
        self.retryable = True


@dataclass(frozen=True, slots=True)
class ProviderReply:
    text: str
    parsed: object | None
    tool_calls: list[dict[str, Any]]
    usage: dict[str, int]


def _as_dict(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        return dumped if isinstance(dumped, dict) else {}
    return {}


def _json_value(text: str) -> object | None:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.startswith("json"):
            candidate = candidate[4:]
    try:
        return json.loads(candidate)
    except (ValueError, TypeError):
        return None


def _function_arguments(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        parsed = _json_value(value)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _deepseek_required_schema(value: object) -> object:
    """Normalize object schemas for DeepSeek's strict Responses validator."""

    if isinstance(value, list):
        return [_deepseek_required_schema(item) for item in value]
    if not isinstance(value, dict):
        return value

    normalized = {
        key: _deepseek_required_schema(item) for key, item in value.items()
    }
    properties = normalized.get("properties")
    if isinstance(properties, dict):
        normalized["required"] = list(properties)
    return normalized


class OpenAITransport:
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
        self.retry_attempts = max(1, retry_attempts)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._client = client or OpenAI(
            api_key=api_key,
            base_url=profile.base_url,
            timeout=timeout_seconds,
            max_retries=0,
        )

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        tools: list[dict[str, Any]] | None = None,
        images: list[dict[str, str]] | None = None,
        retry_callback: RetryCallback | None = None,
    ) -> ProviderReply:
        if images and not self.profile.vision:
            raise ProviderError("The active model profile does not support images.")
        last_error: Exception | None = None
        for attempt in range(1, self.retry_attempts + 1):
            try:
                return self._complete_once(
                    system_prompt,
                    user_prompt,
                    schema_name,
                    schema,
                    tools or [],
                    images or [],
                )
            except Exception as exc:
                last_error = exc
            if attempt == self.retry_attempts:
                break
            if retry_callback is not None:
                retry_callback(attempt + 1, self.retry_attempts)
            delay = self.retry_backoff_seconds * (2 ** (attempt - 1))
            if delay > 0:
                time.sleep(delay)
        assert last_error is not None
        raise ProviderError() from last_error

    def _complete_once(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        tools: list[dict[str, Any]],
        images: list[dict[str, str]],
    ) -> ProviderReply:
        try:
            if self.profile.wire_api == "responses":
                response = self._responses(system_prompt, user_prompt, schema_name, schema, tools, images)
                return self._normalize_response(response)
            if self.profile.wire_api == "chat_completions":
                response = self._chat(system_prompt, user_prompt, schema_name, schema, tools, images)
                return self._normalize_chat(response)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError() from exc
        raise ProviderError("The selected model wire API is unsupported.")

    def _responses(self, system: str, prompt: str, name: str, schema: dict[str, Any], tools: list[dict[str, Any]], images: list[dict[str, str]]) -> Any:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
        for image in images:
            content.append({"type": "input_image", "image_url": f"data:{image['media_type']};base64,{image['data_base64']}"})
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "instructions": system,
            "input": [{"role": "user", "content": content}],
        }
        if self.profile.provider != "deepseek":
            kwargs["store"] = False
        if self.profile.reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": self.profile.reasoning_effort}
        if self.profile.structured_output:
            output_schema = (
                _deepseek_required_schema(schema)
                if self.profile.provider == "deepseek"
                else schema
            )
            kwargs["text"] = {"format": {"type": "json_schema", "name": name, "schema": output_schema, "strict": True}}
        if tools and self.profile.tool_calling:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "name": item["name"],
                    "description": item.get("description", ""),
                    "parameters": (
                        _deepseek_required_schema(item["parameters"])
                        if self.profile.provider == "deepseek"
                        else item["parameters"]
                    ),
                    "strict": True,
                }
                for item in tools
            ]
        return self._client.responses.create(**kwargs)

    def _chat(self, system: str, prompt: str, name: str, schema: dict[str, Any], tools: list[dict[str, Any]], images: list[dict[str, str]]) -> Any:
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for image in images:
            content.append({"type": "image_url", "image_url": {"url": f"data:{image['media_type']};base64,{image['data_base64']}"}})
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
        }
        if self.profile.reasoning_effort is not None:
            kwargs["reasoning_effort"] = self.profile.reasoning_effort
        if self.profile.structured_output:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": True}}
        if tools and self.profile.tool_calling:
            kwargs["tools"] = [{"type": "function", "function": {"name": item["name"], "description": item.get("description", ""), "parameters": item["parameters"]}} for item in tools]
        return self._client.chat.completions.create(**kwargs)

    def _normalize_response(self, response: Any) -> ProviderReply:
        raw_text = getattr(response, "output_text", None)
        text = raw_text if isinstance(raw_text, str) else ""
        output = getattr(response, "output", None)
        tool_calls: list[dict[str, Any]] = []
        text_parts: list[str] = []
        for item in output or []:
            data = _as_dict(item)
            if data.get("type") == "function_call":
                tool_calls.append(
                    {
                        "call_id": data.get("call_id", data.get("id", "call_1")),
                        "name": data.get("name", ""),
                        "arguments": _function_arguments(data.get("arguments", "{}")),
                    }
                )
            if not text.strip():
                for content in data.get("content", []) or []:
                    content_data = _as_dict(content)
                    value = content_data.get("text") or content_data.get("value")
                    if isinstance(value, str):
                        text_parts.append(value)
        if not text.strip():
            text = "\n".join(text_parts)
        if (not isinstance(text, str) or not text.strip()) and tool_calls:
            text = json.dumps({"action": "tool", "tool_calls": tool_calls, "final_answer": None, "clarification": None})
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("The model provider returned no usable output.")
        return ProviderReply(text=text, parsed=_json_value(text), tool_calls=tool_calls, usage=_usage(response))

    def _normalize_chat(self, response: Any) -> ProviderReply:
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise ProviderError("The model provider returned no choices.")
        message = getattr(choices[0], "message", None)
        text = getattr(message, "content", None)
        tool_calls: list[dict[str, Any]] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            arguments = _function_arguments(getattr(function, "arguments", "{}"))
            tool_calls.append({"call_id": getattr(call, "id", "call_1"), "name": getattr(function, "name", ""), "arguments": arguments})
        if (not isinstance(text, str) or not text.strip()) and tool_calls:
            text = json.dumps({"action": "tool", "tool_calls": tool_calls, "final_answer": None, "clarification": None})
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("The model provider returned no usable output.")
        return ProviderReply(text=text, parsed=_json_value(text), tool_calls=tool_calls, usage=_usage(response))


def _usage(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    values: dict[str, int] = {}
    for source, target in (
        ("input_tokens", "input_tokens"),
        ("prompt_tokens", "input_tokens"),
        ("output_tokens", "output_tokens"),
        ("completion_tokens", "output_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        if target in values:
            continue
        value = getattr(usage, source, None)
        if isinstance(value, int):
            values[target] = value
    return values


__all__ = ["OpenAITransport", "ProviderError", "ProviderReply"]

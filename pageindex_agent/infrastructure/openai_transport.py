"""Provider-specific wire projection kept outside Research and Application."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from openai import OpenAI

from ..config import ModelProfile
from ..model_contracts import ModelStepInput
from ..ports import RetryCallback


logger = logging.getLogger(__name__)

# The configured gateway rejects the OpenAI SDK default User-Agent with a 403.
# Keep the application identifier explicit for both Responses and Chat paths.
_APPLICATION_USER_AGENT = "pageindex-agent/0.1"
_RETRYABLE_STATUS_CODES = frozenset({408, 409, 429})


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str = "The model provider is unavailable.",
        *,
        status_code: int | None = None,
        request_id: str | None = None,
        error_name: str | None = None,
        source_type: str = "ProviderError",
        retryable: bool = True,
    ):
        super().__init__(message)
        self.code = "provider_unavailable"
        self.public_message = message
        self.status_code = status_code
        self.request_id = request_id
        self.error_name = error_name
        self.source_type = source_type
        self.retryable = retryable


def _status_code(error: BaseException) -> int | None:
    value = getattr(error, "status_code", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    response = getattr(error, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _request_id(error: BaseException) -> str | None:
    value = getattr(error, "request_id", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    getter = getattr(headers, "get", None)
    if callable(getter):
        for name in ("x-request-id", "request-id", "cf-ray"):
            value = getter(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _error_name(error: BaseException) -> str | None:
    body = getattr(error, "body", None)
    if not isinstance(body, Mapping):
        return None
    for key in ("error_name", "error_code", "code", "type"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return None


def _is_retryable(error: BaseException, status_code: int | None) -> bool:
    if status_code is None:
        return True
    return status_code in _RETRYABLE_STATUS_CODES or 500 <= status_code < 600


def _as_provider_error(error: BaseException) -> ProviderError:
    if isinstance(error, ProviderError):
        return error
    status_code = _status_code(error)
    return ProviderError(
        status_code=status_code,
        request_id=_request_id(error),
        error_name=_error_name(error),
        source_type=type(error).__name__,
        retryable=_is_retryable(error, status_code),
    )


def _log_provider_error(error: ProviderError, attempt: int, total: int) -> None:
    logger.warning(
        "provider_request_failed error_type=%s status_code=%s request_id=%s "
        "error_name=%s retry_class=%s retryable=%s retry=%s/%s",
        error.source_type,
        error.status_code,
        error.request_id,
        error.error_name,
        "transient" if error.retryable else "non_retryable",
        error.retryable,
        attempt,
        total,
    )


@dataclass(frozen=True, slots=True)
class ProviderReply:
    text: str = ""
    parsed: object | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    status: str = "completed"
    request_id: str | None = None
    output_items: list[dict[str, Any]] = field(default_factory=list)
    incomplete_reason: str | None = None
    failure: dict[str, Any] | None = None

def _as_dict(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        return dumped if isinstance(dumped, dict) else {}
    values = getattr(value, "__dict__", None)
    if isinstance(values, dict):
        return dict(values)
    return {}


def _json_value(text: str) -> object | None:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.startswith("json"):
            candidate = candidate[4:]
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError):
        return None
    if (
        isinstance(parsed, dict)
        and parsed.get("type") == "object"
        and set(parsed) == {"type", "properties"}
        and isinstance(parsed.get("properties"), dict)
    ):
        return parsed["properties"]
    return parsed


def _function_arguments(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        parsed = _json_value(value)
        if isinstance(parsed, dict):
            return parsed
    return {}


class OpenAITransport:
    def __init__(
        self,
        profile: ModelProfile,
        api_key: str,
        *,
        client: Any | None = None,
        timeout_seconds: float = 120,
        max_retries: int = 5,
        retry_attempts: int | None = None,
        retry_backoff_seconds: float = 1.0,
        event_callback: Callable[[str, Mapping[str, Any]], Any] | None = None,
    ):
        self.profile = profile
        # ``retry_attempts`` is the compatibility spelling for max retries,
        # not the total request count. The first request is always additional.
        selected_retries = max_retries if retry_attempts is None else retry_attempts
        self.max_retries = max(0, selected_retries)
        self.retry_attempts = self.max_retries
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.event_callback = event_callback
        self._client = client or OpenAI(
            api_key=api_key,
            base_url=profile.base_url,
            timeout=timeout_seconds,
            max_retries=0,
            default_headers={"User-Agent": _APPLICATION_USER_AGENT},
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
        prompt_cache_key: str | None = None,
        max_retries_override: int | None = None,
        retry_callback: RetryCallback | None = None,
    ) -> ProviderReply:
        if images and not self.profile.vision:
            raise ProviderError("The active model profile does not support images.")
        last_error: ProviderError | None = None
        max_retries = (
            self.max_retries
            if max_retries_override is None
            else max(0, max_retries_override)
        )
        for attempt in range(0, max_retries + 1):
            try:
                return self._complete_once(
                    system_prompt,
                    user_prompt,
                    schema_name,
                    schema,
                    tools or [],
                    images or [],
                    prompt_cache_key,
                )
            except Exception as exc:
                last_error = _as_provider_error(exc)
                retry_number = attempt + 1
                _log_provider_error(last_error, retry_number, max_retries)
            if (
                last_error is None
                or not last_error.retryable
                or retry_number > max_retries
            ):
                break
            if retry_callback is not None:
                self._notify_retry(retry_callback, retry_number, max_retries, last_error)
            delay = self.retry_backoff_seconds * (2 ** attempt)
            if delay > 0:
                time.sleep(delay)
        assert last_error is not None
        raise last_error

    def responses_step(
        self,
        *,
        instructions: str,
        base_input: list[dict[str, Any]],
        replay_items: list[dict[str, Any]],
        step_input: ModelStepInput,
        tools: list[dict[str, Any]],
        prompt_cache_key: str,
        retry_callback: RetryCallback | None = None,
    ) -> ProviderReply:
        """Send one Responses step with provider-owned replay projection."""

        last_error: ProviderError | None = None
        for attempt in range(0, self.max_retries + 1):
            try:
                return self._responses_step_once(
                    instructions=instructions,
                    base_input=base_input,
                    replay_items=replay_items,
                    step_input=step_input,
                    tools=tools,
                    prompt_cache_key=prompt_cache_key,
                )
            except Exception as exc:
                last_error = _as_provider_error(exc)
                retry_number = attempt + 1
                _log_provider_error(last_error, retry_number, self.max_retries)
            if last_error is None or not last_error.retryable or retry_number > self.max_retries:
                break
            if retry_callback is not None:
                self._notify_retry(retry_callback, retry_number, self.max_retries, last_error)
            delay = self.retry_backoff_seconds * (2 ** attempt)
            if delay > 0:
                time.sleep(delay)
        assert last_error is not None
        raise last_error

    def _notify_retry(self, callback: RetryCallback, retry_number: int, max_retries: int, error: ProviderError) -> None:
        classification = "transient" if error.retryable else "non_retryable"
        self._record_event(
            "agent.provider.retry",
            {
                "retry_number": retry_number,
                "max_retries": max_retries,
                "classification": classification,
            },
        )
        try:
            callback(retry_number, max_retries, classification)
        except TypeError:
            # Existing integrations accepted the original two-argument hook.
            callback(retry_number, max_retries)

    def _responses_step_once(
        self,
        *,
        instructions: str,
        base_input: list[dict[str, Any]],
        replay_items: list[dict[str, Any]],
        step_input: ModelStepInput,
        tools: list[dict[str, Any]],
        prompt_cache_key: str,
    ) -> ProviderReply:
        if step_input.temporary_images and not self.profile.vision:
            raise ProviderError("The active model profile does not support images.", retryable=False)
        if self.profile.provider == "deepseek" and step_input.temporary_images:
            raise ProviderError("DeepSeek does not support image inputs.", retryable=False)
        input_items = [dict(item) for item in base_input]
        input_items.extend(self._replay_items(replay_items))
        for output in step_input.tool_outputs:
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": output.call_id,
                    "output": json.dumps(output.result, ensure_ascii=False, separators=(",", ":")),
                }
            )
        if step_input.state_events:
            input_items.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps({"state_events": list(step_input.state_events)}, ensure_ascii=False, separators=(",", ":")),
                        }
                    ],
                }
            )
        if step_input.temporary_images:
            input_items.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_image",
                            "image_url": f"data:{image['media_type']};base64,{image['data_base64']}",
                        }
                        for image in step_input.temporary_images
                    ],
                }
            )
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "instructions": instructions,
            "input": input_items,
            "tools": [
                {
                    "type": "function",
                    "name": item["name"],
                    "description": item.get("description", ""),
                    "parameters": item["parameters"],
                    "strict": True,
                }
                for item in tools
            ],
        }
        if self.profile.send_max_output_tokens:
            kwargs["max_output_tokens"] = self._max_output_tokens(step_input.operation)
        if self.profile.provider == "openai":
            kwargs["store"] = False
            kwargs["reasoning"] = {"effort": self.profile.effort_for("balanced" if step_input.operation == "finalization" else "fast"), "context": "all_turns"}
            if self.profile.cache_mode == "openai_explicit":
                kwargs["prompt_cache_key"] = prompt_cache_key
        elif self.profile.provider == "deepseek":
            kwargs["reasoning"] = {"effort": self.profile.effort_for("balanced" if step_input.operation == "finalization" else "fast")}
            kwargs["parallel_tool_calls"] = True
        else:
            kwargs["reasoning"] = {"effort": self.profile.effort_for("balanced" if step_input.operation == "finalization" else "fast")}
        self._record_event("agent.provider.request", {
            "provider": self.profile.provider,
            "model": self.profile.model,
            "operation": step_input.operation,
            "input_item_count": len(input_items),
            "tool_output_count": len(step_input.tool_outputs),
            "temporary_image_count": len(step_input.temporary_images),
            "request_fields": sorted(kwargs),
        })
        response = self._client.responses.create(**kwargs)
        self._record_event("agent.provider.response", {
            "provider": self.profile.provider,
            "model": self.profile.model,
            "status": getattr(response, "status", "completed"),
            "request_id": getattr(response, "id", None),
            "usage": _usage(response),
            "output_item_count": len(getattr(response, "output", None) or []),
        })
        return self._normalize_response(response, provider_step=True)

    def _replay_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.profile.responses_replay_mode == "provider_native":
            return [dict(item) for item in items]
        projected: list[dict[str, Any]] = []
        for item in items:
            item_type = item.get("type")
            if item_type == "function_call":
                projected.append(
                    {
                        key: item[key]
                        for key in ("type", "id", "call_id", "name", "arguments")
                        if key in item
                    }
                )
            elif item_type == "function_call_output":
                projected.append(
                    {
                        key: item[key]
                        for key in ("type", "call_id", "output")
                        if key in item
                    }
                )
        return projected

    def _record_event(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if self.event_callback is None:
            return
        try:
            self.event_callback(event_type, dict(payload))
        except Exception:
            logger.warning("Unable to record provider observability event", exc_info=True)

    def _max_output_tokens(self, operation: str) -> int:
        return {
            "research": self.profile.max_output_tokens,
            "visual_finding": self.profile.visual_output_tokens,
            "finalization": self.profile.finalization_output_tokens,
            "protocol_repair": self.profile.protocol_repair_output_tokens,
        }.get(operation, self.profile.max_output_tokens)

    def _complete_once(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        tools: list[dict[str, Any]],
        images: list[dict[str, str]],
        prompt_cache_key: str | None,
    ) -> ProviderReply:
        try:
            if self.profile.wire_api == "responses":
                response = self._responses(
                    system_prompt,
                    user_prompt,
                    schema_name,
                    schema,
                    tools,
                    images,
                    prompt_cache_key,
                )
                return self._normalize_response(response)
            if self.profile.wire_api == "chat_completions":
                response = self._chat(system_prompt, user_prompt, schema_name, schema, tools, images)
                return self._normalize_chat(response)
        except ProviderError:
            raise
        except Exception as exc:
            raise _as_provider_error(exc) from exc
        raise ProviderError("The selected model wire API is unsupported.")

    def _responses(
        self,
        system: str,
        prompt: str,
        name: str,
        schema: dict[str, Any],
        tools: list[dict[str, Any]],
        images: list[dict[str, str]],
        prompt_cache_key: str | None,
    ) -> Any:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
        for image in images:
            content.append({"type": "input_image", "image_url": f"data:{image['media_type']};base64,{image['data_base64']}"})
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "instructions": system,
            "input": [{"role": "user", "content": content}],
        }
        kwargs["store"] = False
        if (
            prompt_cache_key
            and self.profile.provider == "openai"
            and self.profile.cache_mode == "openai_explicit"
        ):
            kwargs["prompt_cache_key"] = prompt_cache_key
        if self.profile.reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": self.profile.reasoning_effort}
        if self.profile.structured_output:
            kwargs["text"] = {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}}
        if tools and self.profile.tool_calling:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "name": item["name"],
                    "description": item.get("description", ""),
                    "parameters": item["parameters"],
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

    def _normalize_response(self, response: Any, *, provider_step: bool = False) -> ProviderReply:
        raw_text = getattr(response, "output_text", None)
        text = raw_text if isinstance(raw_text, str) else ""
        output = getattr(response, "output", None)
        tool_calls: list[dict[str, Any]] = []
        text_parts: list[str] = []
        output_items: list[dict[str, Any]] = []
        for item in output or []:
            data = _as_dict(item)
            if data:
                output_items.append(data)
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
        if tool_calls and not isinstance(_json_value(text), dict):
            text = "{}"
        response_status = str(getattr(response, "status", "completed") or "completed")
        status = response_status if response_status in {"completed", "incomplete", "failed"} else "completed"
        incomplete_reason = None
        if status == "incomplete":
            details = getattr(response, "incomplete_details", None)
            incomplete_reason = str(getattr(details, "reason", None) or details or "provider_incomplete")
        request_id = getattr(response, "id", None)
        if not isinstance(request_id, str):
            request_id = None
        if not isinstance(text, str):
            text = ""
        if not text.strip() and not tool_calls and status == "completed":
            if provider_step:
                raise ProviderError("The model provider returned no executable output.", retryable=False)
            raise ProviderError("The model provider returned no usable output.", retryable=False)
        return ProviderReply(text=text, parsed=_json_value(text), tool_calls=tool_calls, usage=_usage(response), status=status, request_id=request_id, output_items=output_items, incomplete_reason=incomplete_reason)

    def _normalize_chat(self, response: Any) -> ProviderReply:
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise ProviderError("The model provider returned no choices.", retryable=False)
        message = getattr(choices[0], "message", None)
        text = getattr(message, "content", None)
        tool_calls: list[dict[str, Any]] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            arguments = _function_arguments(getattr(function, "arguments", "{}"))
            tool_calls.append({"call_id": getattr(call, "id", "call_1"), "name": getattr(function, "name", ""), "arguments": arguments})
        if (not isinstance(text, str) or not text.strip()) and tool_calls:
            text = "{}"
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("The model provider returned no usable output.", retryable=False)
        return ProviderReply(text=text, parsed=_json_value(text), tool_calls=tool_calls, usage=_usage(response))


def _usage(response: Any) -> dict[str, Any]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    values: dict[str, Any] = {}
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
    input_details = getattr(usage, "input_tokens_details", None)
    output_details = getattr(usage, "output_tokens_details", None)
    for details, names in (
        (input_details, (("cached_tokens", "cache_read_tokens"), ("cache_read_tokens", "cache_read_tokens"), ("cache_write_tokens", "cache_write_tokens"), ("cache_miss_tokens", "cache_miss_tokens"))),
        (output_details, (("reasoning_tokens", "reasoning_tokens"),)),
    ):
        for source, target in names:
            value = getattr(details, source, None) if details is not None else None
            if isinstance(value, int) and target not in values:
                values[target] = value
    for source, target in (
        ("reasoning_tokens", "reasoning_tokens"),
        ("cache_read_tokens", "cache_read_tokens"),
        ("cache_write_tokens", "cache_write_tokens"),
        ("cache_miss_tokens", "cache_miss_tokens"),
    ):
        value = getattr(usage, source, None)
        if isinstance(value, int) and target not in values:
            values[target] = value
    return values


__all__ = ["OpenAITransport", "ProviderError", "ProviderReply"]

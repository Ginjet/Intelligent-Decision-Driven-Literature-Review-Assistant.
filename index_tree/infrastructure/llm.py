"""OpenAI-compatible Chat Completions, retry, token, and parsing helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import litellm
from openai import AsyncOpenAI, OpenAI

from ..config import load_project_environment, load_settings
from ..domain.tree import structure_to_list
from ..observability import record_current_event


litellm.drop_params = True

# This gateway rejects the OpenAI SDK default User-Agent, while accepting an
# explicit application identifier. Keep the value shared with the Agent path.
_APPLICATION_USER_AGENT = "pageindex-agent/0.1"
_MAX_CONCURRENT_NODE_SUMMARIES = 300
_DEEPSEEK_DEFAULT_MAX_OUTPUT_TOKENS = 16_384
_DEEPSEEK_JSON_HINT = (
    "Return only valid JSON (json). Example JSON output: "
    '{"result":"example text"}. '
    "If the task specifies another JSON shape, follow that shape exactly."
)
_DEEPSEEK_RETRY_HINT = (
    "Retry the JSON response. Do not return empty content; emit one complete "
    "valid JSON value before stopping."
)
_STRICT_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "result": {
            "type": "string",
            "description": "The requested text or serialized JSON result.",
        }
    },
    "required": ["result"],
    "additionalProperties": False,
}


def _strict_result_format() -> dict[str, object]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "pageindex_enrichment_result",
            "schema": _STRICT_RESULT_SCHEMA,
            "strict": True,
        },
    }


def _llm_runtime_profile() -> dict[str, object]:
    settings = load_settings()
    environment = load_project_environment()
    api_key = environment.get(settings.llm_api_key_env, "").strip()
    if not api_key and settings.llm_api_key_env == "OPENAI_API_KEY":
        api_key = next(
            (
                environment[name].strip()
                for name in ("DEEPSEEK_API_KEY", "CHATGPT_API_KEY")
                if environment.get(name, "").strip()
            ),
            "",
        )
    return {
        "model": getattr(settings, "model", "") or None,
        "base_url": settings.llm_base_url or None,
        "provider": getattr(settings, "llm_provider", "auto"),
        "wire_api": getattr(settings, "llm_wire_api", "chat_completions"),
        "reasoning_effort": settings.llm_reasoning_effort or None,
        "thinking": settings.llm_thinking or None,
        "store": settings.llm_store,
        "timeout": settings.llm_timeout,
        "api_key": api_key or None,
    }


def _is_deepseek_profile(
    profile: Mapping[str, object], model: str | None = None
) -> bool:
    provider = str(profile.get("provider", "auto") or "auto").casefold()
    if provider == "deepseek":
        return True
    if provider == "openai-compatible":
        return False
    base_url = str(profile.get("base_url", "") or "")
    hostname = (urlparse(base_url).hostname or "").casefold()
    model_name = str(model or "").casefold()
    return hostname == "api.deepseek.com" or hostname.endswith(".deepseek.com") or model_name.startswith("deepseek")


def _prepare_messages(
    messages: Sequence[Mapping[str, object]],
    profile: Mapping[str, object],
    model: str | None,
) -> list[dict[str, object]]:
    prepared = [dict(message) for message in messages]
    if not _is_deepseek_profile(profile, model):
        return prepared
    for message in reversed(prepared):
        if message.get("role") != "user" or not isinstance(message.get("content"), str):
            continue
        content = str(message["content"])
        if _DEEPSEEK_JSON_HINT not in content:
            message["content"] = f"{content}\n\n{_DEEPSEEK_JSON_HINT}"
        break
    return prepared


def _retry_messages(
    messages: Sequence[Mapping[str, object]],
    profile: Mapping[str, object],
    model: str | None,
    attempt: int,
) -> list[dict[str, object]]:
    if attempt == 0 or not _is_deepseek_profile(profile, model):
        return [dict(message) for message in messages]
    retried = [dict(message) for message in messages]
    for message in reversed(retried):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            message["content"] = f"{message['content']}\n\n{_DEEPSEEK_RETRY_HINT}"
            break
    return retried


def _effective_max_output_tokens(
    model: str | None,
    profile: Mapping[str, object],
    requested: int | None,
) -> int | None:
    if requested is not None:
        return requested
    if _is_deepseek_profile(profile, model):
        return _DEEPSEEK_DEFAULT_MAX_OUTPUT_TOKENS
    return None


def _chat_completion_kwargs(
    model: str | None,
    messages: Sequence[Mapping[str, object]],
    profile: Mapping[str, object],
    max_output_tokens: int | None = None,
) -> dict[str, object]:
    request_messages = _prepare_messages(messages, profile, model)
    kwargs: dict[str, object] = {"model": model, "messages": request_messages}
    if profile["reasoning_effort"]:
        kwargs["reasoning_effort"] = profile["reasoning_effort"]
    if profile["thinking"]:
        kwargs["extra_body"] = {"thinking": {"type": profile["thinking"]}}
    if profile["store"] and not _is_deepseek_profile(profile, model):
        kwargs["store"] = True
    if max_output_tokens is not None:
        kwargs["max_tokens"] = max_output_tokens
    kwargs["response_format"] = (
        {"type": "json_object"}
        if _is_deepseek_profile(profile, model)
        else _strict_result_format()
    )
    return kwargs


def _openai_client(profile: Mapping[str, object]) -> OpenAI:
    api_key = profile.get("api_key")
    base_url = profile.get("base_url")
    return OpenAI(
        api_key=api_key if isinstance(api_key, str) and api_key else "not-required",
        base_url=base_url if isinstance(base_url, str) and base_url else None,
        timeout=float(profile["timeout"]),
        max_retries=0,
        default_headers={"User-Agent": _APPLICATION_USER_AGENT},
    )


def _chat_completion_content(response: object) -> tuple[str, str]:
    choices = getattr(response, "choices", None)
    if not isinstance(choices, list) or not choices:
        raise ValueError("Chat Completions response has no choices")
    choice = choices[0]
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ValueError("Chat Completions response content must be text")
    finish_reason = (
        "max_output_reached"
        if getattr(choice, "finish_reason", None) == "length"
        else "finished"
    )
    return content, finish_reason


def _responses_input(messages: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if not isinstance(role, str) or not isinstance(content, str):
            raise ValueError("Responses input messages must have string role and content")
        result.append(
            {
                "role": role,
                "content": [{"type": "input_text", "text": content}],
            }
        )
    return result


def _responses_kwargs(
    model: str | None,
    messages: Sequence[Mapping[str, object]],
    profile: Mapping[str, object],
    max_output_tokens: int | None = None,
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "model": model,
        "input": _responses_input(_prepare_messages(messages, profile, model)),
        "text": {
            "format": {
                "type": "json_schema",
                "name": "pageindex_enrichment_result",
                "schema": _STRICT_RESULT_SCHEMA,
                "strict": True,
            }
        },
    }
    if not _is_deepseek_profile(profile, model):
        kwargs["store"] = bool(profile["store"])
    if profile["reasoning_effort"]:
        kwargs["reasoning"] = {"effort": profile["reasoning_effort"]}
    if max_output_tokens is not None:
        kwargs["max_output_tokens"] = max_output_tokens
    return kwargs


def _responses_content(response: object) -> tuple[str, str]:
    content = getattr(response, "output_text", None)
    if not isinstance(content, str):
        raise ValueError("Responses response output_text must be text")
    status = str(getattr(response, "status", "completed") or "completed")
    finish_reason = "max_output_reached" if status == "incomplete" else "finished"
    return content, finish_reason


def _unwrap_strict_result(
    content: str,
    *,
    allow_plain_text: bool = False,
    allow_unwrapped_json: bool = False,
) -> str:
    try:
        value = json.loads(content)
    except json.JSONDecodeError as exc:
        if allow_plain_text and content.strip():
            return content.strip()
        raise ValueError("Structured LLM response was not valid JSON") from exc
    if not isinstance(value, dict) or set(value) != {"result"}:
        if allow_unwrapped_json and isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        if allow_plain_text and isinstance(value, str) and value.strip():
            return value.strip()
        raise ValueError("Structured LLM response must be the strict result object")
    result = value["result"]
    if not isinstance(result, str):
        raise ValueError("Structured LLM result must be text")
    return result


def count_tokens(text: str | None, model: str | None = None) -> int:
    if not text:
        return 0
    return litellm.token_counter(model=model, text=text)


def _llm_trace_payload(
    operation_id: str,
    model: str | None,
    prompt: str,
    messages: Sequence[Mapping[str, object]],
    max_output_tokens: int | None = None,
) -> dict[str, object]:
    return {
        "operation_id": operation_id,
        "model": model or "",
        "prompt": prompt,
        "messages": [dict(message) for message in messages],
        "prompt_chars": len(prompt),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "message_count": len(messages),
        "max_output_tokens": max_output_tokens,
    }


def llm_completion(
    model: str | None,
    prompt: str,
    chat_history: Sequence[Mapping[str, object]] | None = None,
    return_finish_reason: bool = False,
    max_output_tokens: int | None = None,
):
    profile = _llm_runtime_profile()
    if not model:
        configured_model = profile.get("model")
        model = configured_model if isinstance(configured_model, str) else None
    if model:
        model = model.removeprefix("litellm/")
    if max_output_tokens is not None and (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or max_output_tokens < 1
    ):
        raise ValueError("max_output_tokens must be a positive integer or None")
    messages = (
        [*chat_history, {"role": "user", "content": prompt}]
        if chat_history
        else [{"role": "user", "content": prompt}]
    )
    messages = _prepare_messages(messages, profile, model)
    effective_max_output_tokens = _effective_max_output_tokens(
        model, profile, max_output_tokens
    )
    operation_id = f"llm_{uuid4().hex}"
    trace_payload = _llm_trace_payload(
        operation_id, model, prompt, messages, effective_max_output_tokens
    )
    started = time.perf_counter()
    record_current_event("llm.started", payload=trace_payload)
    last_error_type: str | None = None
    for attempt in range(10):
        try:
            request_messages = _retry_messages(messages, profile, model, attempt)
            with _openai_client(profile) as client:
                if profile.get("wire_api", "chat_completions") == "responses":
                    response = client.responses.create(
                        **_responses_kwargs(
                            model,
                            request_messages,
                            profile,
                            max_output_tokens=effective_max_output_tokens,
                        )
                    )
                    content, finish_reason = _responses_content(response)
                else:
                    response = client.chat.completions.create(
                        **_chat_completion_kwargs(
                            model,
                            request_messages,
                            profile,
                            max_output_tokens=effective_max_output_tokens,
                        )
                    )
                    content, finish_reason = _chat_completion_content(response)
            content = _unwrap_strict_result(
                content,
                allow_unwrapped_json=_is_deepseek_profile(profile, model),
            )
            record_current_event(
                "llm.completed",
                payload={
                    **trace_payload,
                    "attempts": attempt + 1,
                    "finish_reason": finish_reason,
                    "response": content,
                    "response_chars": len(content),
                },
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            return (content, finish_reason) if return_finish_reason else content
        except Exception as exc:
            last_error_type = type(exc).__name__
            logging.error("Error: %s", exc)
            record_current_event(
                "llm.retry",
                payload={**trace_payload, "attempt": attempt + 1},
                error_type=last_error_type,
            )
            if attempt < 9:
                time.sleep(1)
    logging.error("Max retries reached for prompt: %s", prompt)
    record_current_event(
        "llm.failed",
        payload={
            **trace_payload,
            "attempts": 10,
        },
        duration_ms=(time.perf_counter() - started) * 1000,
        error_type=last_error_type,
    )
    return ("", "error") if return_finish_reason else ""


async def llm_acompletion(
    model: str | None,
    prompt: str,
    *,
    allow_plain_text: bool = False,
    max_output_tokens: int | None = None,
) -> str:
    profile = _llm_runtime_profile()
    if not model:
        configured_model = profile.get("model")
        model = configured_model if isinstance(configured_model, str) else None
    if model:
        model = model.removeprefix("litellm/")
    messages = [{"role": "user", "content": prompt}]
    messages = _prepare_messages(messages, profile, model)
    effective_max_output_tokens = _effective_max_output_tokens(
        model, profile, max_output_tokens
    )
    operation_id = f"llm_{uuid4().hex}"
    trace_payload = _llm_trace_payload(
        operation_id, model, prompt, messages, effective_max_output_tokens
    )
    started = time.perf_counter()
    record_current_event("llm.started", payload=trace_payload)
    last_error_type: str | None = None
    for attempt in range(10):
        try:
            request_messages = _retry_messages(messages, profile, model, attempt)
            api_key = profile.get("api_key")
            base_url = profile.get("base_url")
            async with AsyncOpenAI(
                api_key=(
                    api_key
                    if isinstance(api_key, str) and api_key
                    else "not-required"
                ),
                base_url=base_url if isinstance(base_url, str) and base_url else None,
                timeout=float(profile["timeout"]),
                max_retries=0,
                default_headers={"User-Agent": _APPLICATION_USER_AGENT},
            ) as client:
                if profile.get("wire_api", "chat_completions") == "responses":
                    response = await client.responses.create(
                        **_responses_kwargs(
                            model,
                            request_messages,
                            profile,
                            max_output_tokens=effective_max_output_tokens,
                        )
                    )
                    content, finish_reason = _responses_content(response)
                else:
                    response = await client.chat.completions.create(
                        **_chat_completion_kwargs(
                            model,
                            request_messages,
                            profile,
                            max_output_tokens=effective_max_output_tokens,
                        )
                    )
                    content, finish_reason = _chat_completion_content(response)
            if finish_reason == "max_output_reached":
                raise ValueError("Structured LLM response reached its output limit")
            content = _unwrap_strict_result(
                content,
                allow_plain_text=allow_plain_text,
                allow_unwrapped_json=_is_deepseek_profile(profile, model),
            )
            record_current_event(
                "llm.completed",
                payload={
                    **trace_payload,
                    "attempts": attempt + 1,
                    "response": content,
                    "response_chars": len(content),
                },
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            return content
        except Exception as exc:
            last_error_type = type(exc).__name__
            logging.error("Error: %s", exc)
            record_current_event(
                "llm.retry",
                payload={**trace_payload, "attempt": attempt + 1},
                error_type=last_error_type,
            )
            if attempt < 9:
                await asyncio.sleep(1)
    logging.error("Max retries reached for prompt: %s", prompt)
    record_current_event(
        "llm.failed",
        payload={**trace_payload, "attempts": 10},
        duration_ms=(time.perf_counter() - started) * 1000,
        error_type=last_error_type,
    )
    return ""


def get_json_content(response: str) -> str:
    start_index = response.find("```json")
    if start_index != -1:
        response = response[start_index + 7 :]
    end_index = response.rfind("```")
    if end_index != -1:
        response = response[:end_index]
    return response.strip()


def extract_json(content: str) -> object:
    try:
        start_index = content.find("```json")
        if start_index != -1:
            end_index = content.rfind("```")
            json_content = content[start_index + 7 : end_index].strip()
        else:
            json_content = content.strip()
        json_content = json_content.replace("None", "null")
        json_content = json_content.replace("\n", " ").replace("\r", " ")
        json_content = " ".join(json_content.split())
        return json.loads(json_content)
    except json.JSONDecodeError as exc:
        logging.error("Failed to extract JSON: %s", exc)
        try:
            return json.loads(json_content.replace(",]", "]").replace(",}", "}"))
        except (json.JSONDecodeError, UnboundLocalError):
            logging.error("Failed to parse JSON even after cleanup")
            return {}
    except Exception as exc:
        logging.error("Unexpected error while extracting JSON: %s", exc)
        return {}


def _node_summary_source(node: Mapping[str, Any]) -> str | None:
    direct_text = node.get("text")
    if isinstance(direct_text, str) and direct_text.strip():
        return direct_text.strip()

    child_parts = []
    children = node.get("nodes")
    if isinstance(children, list):
        for child in children:
            if not isinstance(child, Mapping):
                continue
            title = child.get("title")
            content = child.get("summary") or child.get("text")
            if not isinstance(content, str) or not content.strip():
                continue
            prefix = f"{title}: " if isinstance(title, str) and title.strip() else ""
            child_parts.append(prefix + content.strip())
    if child_parts:
        return "\n\n".join(child_parts)

    title = node.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return None


async def generate_node_summary(
    node: Mapping[str, Any], model: str | None = None
) -> str:
    source = _node_summary_source(node)
    if source is None:
        raise ValueError("node has no text, child content, or title to summarize")
    prompt = f"""You are given a part of a document, your task is to generate a description of the partial document about what are main points covered in the partial document.

    Partial Document Text: {source}

    Return only valid JSON. The JSON must have this shape:
    {{"result": "a concise description of the main points"}}
    Put the description in the string value of `result`, and do not include any other text.
    """
    return await llm_acompletion(
        model,
        prompt,
        allow_plain_text=True,
        max_output_tokens=1024,
    )


class SummaryGenerationError(RuntimeError):
    def __init__(self, failed_node_ids: list[str]) -> None:
        self.failed_node_ids = tuple(failed_node_ids)
        super().__init__(
            f"summary generation failed for nodes: {', '.join(failed_node_ids)}"
        )


async def generate_summaries_for_structure(structure, model: str | None = None):
    nodes = [
        node
        for node in structure_to_list(structure)
        if not str(node.get("summary", "")).strip()
        and _node_summary_source(node) is not None
    ]
    semaphore = asyncio.Semaphore(_MAX_CONCURRENT_NODE_SUMMARIES)

    async def generate_one(node: Mapping[str, Any]) -> str:
        async with semaphore:
            return await generate_node_summary(node, model=model)

    results = await asyncio.gather(
        *(generate_one(node) for node in nodes),
        return_exceptions=True,
    )
    failed_node_ids = []
    for node, result in zip(nodes, results):
        if isinstance(result, BaseException):
            if isinstance(
                result,
                (asyncio.CancelledError, KeyboardInterrupt, SystemExit, MemoryError),
            ):
                raise result
            node_id = str(node.get("node_id", "<unknown>"))
            logging.error(
                "node_summary_generation_failed node_id=%s error_type=%s error=%s",
                node_id,
                type(result).__name__,
                " ".join(str(result).split())[:1000],
            )
            failed_node_ids.append(node_id)
        elif not isinstance(result, str) or not result.strip():
            failed_node_ids.append(str(node.get("node_id", "<unknown>")))
        else:
            node["summary"] = result
    if failed_node_ids:
        raise SummaryGenerationError(failed_node_ids)
    return structure


def generate_doc_description(structure: object, model: str | None = None) -> str:
    prompt = f"""Your are an expert in generating descriptions for a document.
    You are given a structure of a document. Your task is to generate a one-sentence description for the document, which makes it easy to distinguish the document from other documents.

    Document Structure: {structure}

    Return only valid JSON. The JSON must have this shape:
    {{"result": "a one-sentence document description"}}
    Put the description in the string value of `result`, and do not include any other text.
    """
    return llm_completion(model, prompt, max_output_tokens=512)


__all__ = [
    "count_tokens",
    "extract_json",
    "generate_doc_description",
    "generate_node_summary",
    "generate_summaries_for_structure",
    "SummaryGenerationError",
    "get_json_content",
    "llm_acompletion",
    "llm_completion",
]

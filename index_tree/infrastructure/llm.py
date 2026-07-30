"""LiteLLM transport, retry, token, and response parsing helpers."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

import litellm

from ..config import load_project_environment, load_settings
from ..domain.tree import structure_to_list


litellm.drop_params = True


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
        "wire_api": settings.llm_wire_api,
        "base_url": settings.llm_base_url or None,
        "reasoning_effort": settings.llm_reasoning_effort or None,
        "store": settings.llm_store,
        "api_key": api_key or None,
    }


def _responses_kwargs(
    model: str | None,
    messages: Sequence[Mapping[str, object]],
    profile: Mapping[str, object],
    max_output_tokens: int | None = None,
) -> dict[str, object]:
    kwargs: dict[str, object] = {"model": model, "input": list(messages)}
    if profile["base_url"]:
        kwargs["base_url"] = profile["base_url"]
    if profile["reasoning_effort"]:
        kwargs["reasoning"] = {"effort": profile["reasoning_effort"]}
    kwargs["store"] = profile["store"]
    if profile["api_key"]:
        kwargs["api_key"] = profile["api_key"]
    if max_output_tokens is not None:
        kwargs["max_output_tokens"] = max_output_tokens
    return kwargs


def _responses_finish_reason(response: object) -> str:
    return (
        "max_output_reached"
        if getattr(response, "status", None) == "incomplete"
        else "finished"
    )


def count_tokens(text: str | None, model: str | None = None) -> int:
    if not text:
        return 0
    return litellm.token_counter(model=model, text=text)


def llm_completion(
    model: str | None,
    prompt: str,
    chat_history: Sequence[Mapping[str, object]] | None = None,
    return_finish_reason: bool = False,
    max_output_tokens: int | None = None,
):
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
    profile = _llm_runtime_profile()
    for attempt in range(10):
        try:
            if profile["wire_api"] == "responses":
                response = litellm.responses(
                    **_responses_kwargs(
                        model,
                        messages,
                        profile,
                        max_output_tokens=max_output_tokens,
                    )
                )
                content = response.output_text
                finish_reason = _responses_finish_reason(response)
            else:
                completion_kwargs: dict[str, object] = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0,
                }
                for key in ("base_url", "api_key", "reasoning_effort", "store"):
                    if profile[key] is not None:
                        completion_kwargs[key] = profile[key]
                if max_output_tokens is not None:
                    completion_kwargs["max_tokens"] = max_output_tokens
                response = litellm.completion(**completion_kwargs)
                content = response.choices[0].message.content
                finish_reason = (
                    "max_output_reached"
                    if response.choices[0].finish_reason == "length"
                    else "finished"
                )
            return (content, finish_reason) if return_finish_reason else content
        except Exception as exc:
            logging.error("Error: %s", exc)
            if attempt < 9:
                time.sleep(1)
    logging.error("Max retries reached for prompt: %s", prompt)
    return ("", "error") if return_finish_reason else ""


async def llm_acompletion(model: str | None, prompt: str) -> str:
    if model:
        model = model.removeprefix("litellm/")
    messages = [{"role": "user", "content": prompt}]
    profile = _llm_runtime_profile()
    for attempt in range(10):
        try:
            if profile["wire_api"] == "responses":
                response = await litellm.aresponses(
                    **_responses_kwargs(model, messages, profile)
                )
                return response.output_text
            completion_kwargs: dict[str, object] = {
                "model": model,
                "messages": messages,
                "temperature": 0,
            }
            for key in ("base_url", "api_key", "reasoning_effort", "store"):
                if profile[key] is not None:
                    completion_kwargs[key] = profile[key]
            response = await litellm.acompletion(**completion_kwargs)
            return response.choices[0].message.content
        except Exception as exc:
            logging.error("Error: %s", exc)
            if attempt < 9:
                await asyncio.sleep(1)
    logging.error("Max retries reached for prompt: %s", prompt)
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


def _node_summary_source(node: Mapping[str, Any]) -> str:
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
    raise ValueError("node has no text, child content, or title to summarize")


async def generate_node_summary(
    node: Mapping[str, Any], model: str | None = None
) -> str:
    source = _node_summary_source(node)
    prompt = f"""You are given a part of a document, your task is to generate a description of the partial document about what are main points covered in the partial document.

    Partial Document Text: {source}

    Directly return the description, do not include any other text.
    """
    return await llm_acompletion(model, prompt)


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
    ]
    results = await asyncio.gather(
        *(generate_node_summary(node, model=model) for node in nodes),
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

    Directly return the description, do not include any other text.
    """
    return llm_completion(model, prompt)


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

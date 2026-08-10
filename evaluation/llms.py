"""Protocol-aware Ragas LLM adapter for the evaluation scorer.

Ragas 0.4.3 collections metrics require a modern ``InstructorBaseRagasLLM``
instance and call ``llm.agenerate(prompt, response_model)``.  Ragas' own
``llm_factory`` hardcodes ``chat.completions``, so the Responses and Messages
protocols need a custom subclass.  This module provides one: it builds the
underlying SDK client for the resolved wire protocol, wraps it with
Instructor's v2 ``AsyncInstructor``, and dispatches through the unified
``.create(messages=..., response_model=...)`` entry which routes to
``chat.completions`` / ``responses`` / ``messages`` as appropriate.

The ragas base class is attached lazily (inside ``build_protocol_llm``) so this
module stays importable in environments without the evaluation dependency
group, keeping the default Agent/PageIndex import graph Ragas-free.
"""

from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def build_protocol_llm(
    *,
    protocol: str,
    model: str,
    api_key: str,
    base_url: str,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    request_timeout_seconds: float = 120,
):
    """Build a protocol-aware judge LLM bound to Ragas' ``InstructorBaseRagasLLM``."""
    from ragas.llms.base import InstructorBaseRagasLLM

    class RagasProtocolLLM(InstructorBaseRagasLLM):
        """An InstructorBaseRagasLLM that dispatches on the wire protocol."""

        def __init__(
            self,
            *,
            protocol: str,
            model: str,
            api_key: str,
            base_url: str,
            temperature: float,
            max_tokens: int | None,
            request_timeout_seconds: float,
        ):
            if protocol not in {"chat_completions", "responses", "messages"}:
                raise ValueError(f"unsupported wire protocol: {protocol}")
            self.protocol = protocol
            self.model = model
            self.api_key = api_key
            self.base_url = base_url
            self.temperature = temperature
            self.max_tokens = max_tokens
            self.request_timeout_seconds = request_timeout_seconds
            self._instructor: Any | None = None

        def _ensure_client(self) -> Any:
            if self._instructor is not None:
                return self._instructor
            import instructor
            from instructor import Mode

            if self.protocol == "messages":
                from anthropic import AsyncAnthropic

                # The anthropic SDK always appends `/v1/messages` to base_url, so
                # strip a trailing `/v1` (or a concrete `/messages` suffix) that
                # belongs to the wire endpoint, leaving the bare root the SDK
                # extends.  e.g. https://.../zen/go/v1 -> https://.../zen/go so
                # the SDK requests https://.../zen/go/v1/messages.
                import re as _re

                root = _re.sub(r"/v1/?$", "", self.base_url.rstrip("/"))
                root = _re.sub(r"/messages/?$", "", root)
                client = AsyncAnthropic(
                    api_key=self.api_key,
                    base_url=root,
                    timeout=self.request_timeout_seconds,
                    max_retries=0,
                )
                # Go's Messages gateway rejects `tool_choice`, which the TOOLS
                # mode sends; JSON mode asks for a JSON object in the text
                # output and works with dict/list response models.
                self._instructor = instructor.from_anthropic(
                    client,
                    model=self.model,
                    mode=Mode.JSON,
                )
            else:
                from openai import AsyncOpenAI

                client = AsyncOpenAI(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    timeout=self.request_timeout_seconds,
                    max_retries=0,
                )
                mode = (
                    Mode.RESPONSES_TOOLS
                    if self.protocol == "responses"
                    else Mode.JSON
                )
                self._instructor = instructor.from_openai(
                    client,
                    model=self.model,
                    mode=mode,
                )
            return self._instructor

        def _request_kwargs(self) -> dict[str, Any]:
            if self.protocol == "responses":
                # Reasoning/Responses models may reject temperature; only cap length.
                if self.max_tokens is None:
                    return {}
                return {"max_output_tokens": self.max_tokens}
            if self.protocol == "messages":
                # Anthropic Messages requires max_tokens (no "unlimited" mode);
                # fall back to a generous cap when the profile leaves it unset.
                return {
                    "temperature": self.temperature,
                    "max_tokens": self.max_tokens if self.max_tokens is not None else 8192,
                }
            from .config import requires_temperature_one

            temperature = (
                1.0 if requires_temperature_one(self.model) else self.temperature
            )
            kwargs: dict[str, Any] = {"temperature": temperature}
            if self.max_tokens is not None:
                kwargs["max_tokens"] = self.max_tokens
            return kwargs

        async def agenerate(self, prompt: str, response_model: type[T]) -> T:
            instructor_client = self._ensure_client()
            messages = [{"role": "user", "content": prompt}]
            return await instructor_client.create(
                messages=messages,
                response_model=response_model,
                **self._request_kwargs(),
            )

        def generate(self, prompt: str, response_model: type[T]) -> T:
            import asyncio

            return asyncio.run(self.agenerate(prompt, response_model))

    return RagasProtocolLLM(
        protocol=protocol,
        model=model,
        api_key=api_key,
        base_url=base_url,
        temperature=temperature,
        max_tokens=max_tokens,
        request_timeout_seconds=request_timeout_seconds,
    )


__all__ = ["build_protocol_llm"]

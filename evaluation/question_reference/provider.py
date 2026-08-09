"""Provider wiring that reuses the Agent profile and OpenAI-compatible transport."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pageindex_agent.config import ModelProfile, load_agent_config
from pageindex_agent.infrastructure.openai_transport import (
    OpenAITransport,
    ProviderReply,
)

from .contracts import QuestionReferenceInput, ValidationIssue
from .prompts import (
    PROMPT_VERSION,
    REWRITE_DECISION_SCHEMA,
    REWRITE_SYSTEM_PROMPT,
    VALIDATION_DECISION_SCHEMA,
    VALIDATION_SYSTEM_PROMPT,
    prompt_hashes,
    rewrite_user_prompt,
    validation_user_prompt,
)


DEFAULT_PROFILE_NAME = "opencode-deepseek-v4-flash"


class QuestionReferenceProviderError(RuntimeError):
    """A provider failure that must never leak credential material."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.code = "provider_unavailable"
        self.retryable = retryable


def _safe_exception_message(error: BaseException) -> str:
    message = str(error)
    lowered = message.casefold()
    for marker in ("api_key", "secret", "authorization", "bearer ", "sk-"):
        if marker in lowered:
            return f"{type(error).__name__} (redacted)"
    return f"{type(error).__name__}: {message[:300]}"


class QuestionReferenceProvider:
    def __init__(
        self,
        profile: ModelProfile,
        api_key: str,
        *,
        transport: OpenAITransport | None = None,
        timeout_seconds: float = 300,
        retry_attempts: int = 5,
        retry_backoff_seconds: float = 1.0,
    ):
        self.profile = profile
        self.transport = transport or OpenAITransport(
            profile,
            api_key,
            timeout_seconds=timeout_seconds,
            retry_attempts=retry_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
        )

    def rewrite(
        self,
        *,
        question_input: QuestionReferenceInput,
        previous_issues: list[ValidationIssue] | None = None,
        prompt_version: str = PROMPT_VERSION,
    ) -> ProviderReply:
        if prompt_version != PROMPT_VERSION:
            raise QuestionReferenceProviderError("prompt version mismatch")
        user_prompt = rewrite_user_prompt(question_input, previous_issues=previous_issues)
        return self.transport.complete(
            system_prompt=REWRITE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_name="question_reference_rewrite_decision",
            schema=REWRITE_DECISION_SCHEMA,
            prompt_cache_key=f"{PROMPT_VERSION}:{self.profile.model}",
        )

    def validate(
        self,
        *,
        question_input: QuestionReferenceInput,
        candidate_question_zh: str,
        decision: str,
        reason: str,
        referent_changes: list[dict[str, Any]],
        prompt_version: str = PROMPT_VERSION,
    ) -> ProviderReply:
        if prompt_version != PROMPT_VERSION:
            raise QuestionReferenceProviderError("prompt version mismatch")
        user_prompt = validation_user_prompt(
            question_input,
            candidate_question_zh=candidate_question_zh,
            decision=decision,
            reason=reason,
            referent_changes=referent_changes,
        )
        return self.transport.complete(
            system_prompt=VALIDATION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_name="question_reference_validation_decision",
            schema=VALIDATION_DECISION_SCHEMA,
            prompt_cache_key=f"{PROMPT_VERSION}:{self.profile.model}:validation",
        )


def profile_fingerprint(profile: ModelProfile) -> str:
    values = {
        "provider": profile.provider,
        "model": profile.model,
        "base_url": profile.base_url,
        "wire_api": profile.wire_api,
        "credential_env": profile.credential_env,
        "prompt_version": PROMPT_VERSION,
    }
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def profile_snapshot(profile: ModelProfile, *, profile_name: str) -> dict[str, Any]:
    return {
        "profile_name": profile_name,
        "provider": profile.provider,
        "model": profile.model,
        "base_url": profile.base_url,
        "wire_api": profile.wire_api,
        "credential_env": profile.credential_env,
        "prompt_version": PROMPT_VERSION,
        "prompt_hashes": prompt_hashes(),
        "credential_present": False,
    }


def load_question_reference_provider(
    config_path: str | Path | None = None,
    *,
    profile_name: str = DEFAULT_PROFILE_NAME,
    api_key: str | None = None,
    transport: OpenAITransport | None = None,
    timeout_seconds: float = 300,
    retry_attempts: int = 5,
    retry_backoff_seconds: float = 1.0,
    environ: Mapping[str, str] | None = None,
) -> tuple[QuestionReferenceProvider, dict[str, Any]]:
    config = load_agent_config(config_path, environ=environ)
    profile = config.profile(profile_name)
    key = api_key if api_key is not None else config.api_key(profile_name)
    provider = QuestionReferenceProvider(
        profile,
        key,
        transport=transport,
        timeout_seconds=timeout_seconds,
        retry_attempts=retry_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
    )
    snapshot = profile_snapshot(profile, profile_name=profile_name)
    snapshot["profile_fingerprint"] = profile_fingerprint(profile)
    return provider, snapshot


__all__ = [
    "DEFAULT_PROFILE_NAME",
    "QuestionReferenceProvider",
    "QuestionReferenceProviderError",
    "load_question_reference_provider",
    "profile_fingerprint",
    "profile_snapshot",
]

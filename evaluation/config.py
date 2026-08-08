"""Strict, secret-free configuration for the Ragas evaluation CLI.

Only serves the ``evaluation`` CLI. It reads one committable TOML
(``config/ragas-evaluation.toml`` by default) and optionally one local env
file (``--env-file``). It never reads or mutates ``config/agent.toml``,
``.env.local``, or the production settings. TOML is forbidden from carrying
credential values; only the *name* of a credential environment variable is
allowed.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pageindex_environment import EnvironmentFileError, load_dotenv_file


class EvaluationError(ValueError):
    """Raised when the evaluation configuration is invalid."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


SUPPORTED_RAGAS_PROVIDERS = frozenset({"openai"})
SUPPORTED_ADAPTERS = frozenset({"instructor"})
SUPPORTED_WIRE_APIS = frozenset({"auto", "chat_completions", "responses", "messages"})
# Model names that map to the OpenAI Responses protocol on OpenCode Go.
_RESPONSES_MODELS = frozenset(
    {
        "gpt-5.6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
    }
)
# Model names that map to the Anthropic Messages protocol on OpenCode Go.
_MESSAGES_MODELS = frozenset(
    {
        "minimax-m3",
        "minimax-m2.7",
        "minimax-m2.5",
        "qwen3.8-max",
        "qwen3.7-max",
        "qwen3.7-plus",
        "qwen3.6-plus",
        "qwen3.5-plus",
    }
)
# Model names that map to OpenAI-compatible Chat Completions on OpenCode Go.
_CHAT_MODELS = frozenset(
    {
        "glm-5.2",
        "glm-5.1",
        "glm-5",
        "kimi-k3",
        "kimi-k2.7-code",
        "kimi-k2.6",
        "kimi-k2.5",
        "deepseek-v4-pro",
        "deepseek-v4-flash",
        "mimo-v2.5-pro",
        "mimo-v2.5",
        "mimo-v2-omni",
        "mimo-v2-pro",
        "hy3",
        "hy3-preview",
        "grok-4.5",
    }
)
# Models on OpenCode Go that require temperature to be exactly 1 and reject
# any other value (including 0).  The scorer forces temperature=1 for these.
_FORCED_TEMPERATURE_ONE_MODELS = frozenset(
    {
        "kimi-k3",
        "kimi-k2.7-code",
        "kimi-k2.6",
        "kimi-k2.5",
        "grok-4.5",
    }
)
# Credential values are never allowed inside TOML.  Only the env var NAME may
# appear under ``credential_env``.
_FORBIDDEN_SECRET_FIELDS = frozenset(
    {
        "api_key",
        "apikey",
        "token",
        "secret",
        "credential_value",
        "password",
        "key",
    }
)
# Base URL suffixes that identify a concrete wire protocol; removed to obtain
# the bare root that the underlying SDKs extend with their own path.
_WIRE_URL_SUFFIXES = {
    "/chat/completions": "chat_completions",
    "/responses": "responses",
    "/messages": "messages",
}


class ProfileRuntime(StrictModel):
    temperature: float = Field(default=0.0, ge=0, le=2)
    # None means "no explicit cap": chat_completions/responses omit the
    # parameter and the provider applies its own default output limit.
    max_tokens: int | None = Field(default=None, ge=1)
    request_timeout_seconds: float = Field(default=120, gt=0)
    # None means unlimited: scoring fans out to all pending cases at once.
    # Collection stays serial regardless (the workspace gateway rejects
    # concurrent turns with a 409), so this only governs the judge phase.
    max_concurrency: int | None = Field(default=None, ge=1)
    provider_retries: int = Field(default=2, ge=0)


class EvaluatorProfile(StrictModel):
    provider_id: str = Field(default="opencode-go", min_length=1)
    ragas_provider: Literal["openai"] = "openai"
    adapter: Literal["instructor"] = "instructor"
    wire_api: Literal["auto", "chat_completions", "responses", "messages"] = "auto"
    base_url: str = Field(default="https://opencode.ai/zen/go/v1", min_length=1)
    model: str = Field(min_length=1)
    credential_env: str = Field(min_length=1)
    judge_tier: Literal["baseline", "budget-smoke", "reference"] = "baseline"
    runtime: ProfileRuntime = Field(default_factory=ProfileRuntime)

    @model_validator(mode="after")
    def validate_protocol(self) -> "EvaluatorProfile":
        if self.ragas_provider not in SUPPORTED_RAGAS_PROVIDERS:
            raise ValueError(f"unsupported ragas_provider: {self.ragas_provider}")
        if self.adapter not in SUPPORTED_ADAPTERS:
            raise ValueError(f"unsupported adapter: {self.adapter}")
        if self.wire_api not in SUPPORTED_WIRE_APIS:
            raise ValueError(f"unsupported wire_api: {self.wire_api}")
        if self.credential_env in _FORBIDDEN_SECRET_FIELDS:
            raise ValueError("credential_env must be an environment variable name")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        return self

    def resolved_wire_api(self) -> str:
        """Return the concrete protocol, inferring from the model when ``auto``."""
        if self.wire_api != "auto":
            return self.wire_api
        inferred = infer_wire_api(self.model)
        if inferred is None:
            raise EvaluationError(
                f"Cannot infer the wire protocol for model '{self.model}'. "
                "Set wire_api explicitly or use a known model name."
            )
        return inferred

    def resolved_base_url(self) -> str:
        """Normalize base_url to the bare root the SDKs extend with their path."""
        candidate = self.base_url.rstrip("/")
        for suffix, _protocol in sorted(_WIRE_URL_SUFFIXES.items(), key=lambda item: -len(item[0])):
            if candidate.endswith(suffix):
                return candidate[: -len(suffix)].rstrip("/")
        return candidate


def infer_wire_api(model: str) -> str | None:
    """Infer the wire protocol from a known OpenCode Go model name.

    Only exact matches on the curated Go model catalog are inferred.  Models
    outside the catalog (e.g. OpenAI's ``gpt-4o-mini``) must set ``wire_api``
    explicitly so the protocol is never guessed wrong.
    """
    normalized = model.strip().lower()
    if normalized in _RESPONSES_MODELS:
        return "responses"
    if normalized in _MESSAGES_MODELS:
        return "messages"
    if normalized in _CHAT_MODELS:
        return "chat_completions"
    return None


def requires_temperature_one(model: str) -> bool:
    """Return True when the Go gateway requires temperature to be exactly 1."""
    return model.strip().lower() in _FORCED_TEMPERATURE_ONE_MODELS


def wire_protocol_label(protocol: str) -> str:
    return {
        "chat_completions": "OpenAI-compatible Chat Completions",
        "responses": "OpenAI Responses",
        "messages": "Anthropic Messages",
    }.get(protocol, protocol)


class EvaluationConfig(StrictModel):
    active_profile: str = Field(min_length=1)
    profiles: dict[str, EvaluatorProfile]

    @model_validator(mode="after")
    def validate_active(self) -> "EvaluationConfig":
        if self.active_profile not in self.profiles:
            raise ValueError(f"Unknown active evaluation profile: {self.active_profile}")
        return self

    def profile(self, name: str | None = None) -> EvaluatorProfile:
        selected = name or self.active_profile
        try:
            return self.profiles[selected]
        except KeyError as exc:
            raise EvaluationError(f"Unknown evaluation profile: {selected}") from exc


def _reject_secret_values(raw: Mapping[str, object]) -> None:
    """Reject any TOML key that looks like a credential value."""
    for key in raw:
        if key.casefold().replace("-", "_") in _FORBIDDEN_SECRET_FIELDS:
            raise EvaluationError(
                f"Evaluation TOML must not contain credential values under '{key}'. "
                "Secrets belong in the selected env file only."
            )


def _strip_credential_values(values: Mapping[str, object]) -> dict[str, object]:
    """Remove credential-like keys so Pydantic never sees a secret."""
    return {
        key: value
        for key, value in values.items()
        if key.casefold().replace("-", "_") not in _FORBIDDEN_SECRET_FIELDS
    }


def load_evaluation_config(path: str | Path | None = None) -> EvaluationConfig:
    """Load and strictly validate the committable evaluation TOML."""
    config_path = Path(path or "config/ragas-evaluation.toml")
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EvaluationError(f"Evaluation config not found: {config_path}") from exc
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise EvaluationError(f"Could not read evaluation config: {config_path}") from exc
    if not isinstance(raw, Mapping):
        raise EvaluationError("Evaluation TOML must contain a table")
    allowed = {"active_profile", "profiles"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise EvaluationError(f"Unknown evaluation config keys: {unknown}")
    profiles_raw = raw.get("profiles", {})
    if not isinstance(profiles_raw, Mapping):
        raise EvaluationError("profiles must be a TOML table")
    if not profiles_raw:
        raise EvaluationError("evaluation config must declare at least one profile")
    _reject_secret_values(profiles_raw)
    profiles: dict[str, object] = {}
    for name, profile_raw in profiles_raw.items():
        if not isinstance(profile_raw, Mapping):
            raise EvaluationError(f"profile '{name}' must be a TOML table")
        _reject_secret_values(profile_raw)
        profiles[name] = _strip_credential_values(profile_raw)
    data = {"active_profile": raw.get("active_profile", ""), "profiles": profiles}
    try:
        return EvaluationConfig.model_validate(data)
    except ValidationError as exc:
        raise EvaluationError(f"Invalid evaluation config: {exc}") from exc


def resolve_credential(
    profile: EvaluatorProfile,
    *,
    env_file: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve the profile's API key.

    Precedence: existing process environment > explicit ``--env-file``. An env
    file never overrides a process environment variable. Never returns a value
    sourced from the TOML.
    """
    process = dict(os.environ if environ is None else environ)
    existing = process.get(profile.credential_env, "").strip()
    if existing:
        return existing
    if env_file is not None:
        try:
            selected = load_dotenv_file(env_file)
        except EnvironmentFileError as exc:
            raise EvaluationError(str(exc)) from exc
        value = selected.get(profile.credential_env, "").strip()
        if value:
            return value
    raise EvaluationError(
        f"Missing API key for evaluation profile '{profile.provider_id}'. "
        f"Set the process environment variable {profile.credential_env} or pass "
        "--env-file with that variable."
    )


def profile_manifest(
    profile: EvaluatorProfile,
    *,
    profile_name: str,
) -> dict[str, object]:
    """Redacted profile snapshot for the run manifest (never a key value)."""
    try:
        protocol = profile.resolved_wire_api()
    except EvaluationError:
        protocol = "unknown"
    return {
        "profile": profile_name,
        "provider_id": profile.provider_id,
        "ragas_provider": profile.ragas_provider,
        "adapter": profile.adapter,
        "wire_api": profile.wire_api,
        "resolved_wire_api": protocol,
        "base_url": profile.resolved_base_url(),
        "model": profile.model,
        "judge_tier": profile.judge_tier,
        "credential_env": profile.credential_env,
        "credential_present": False,
        "runtime": profile.runtime.model_dump(mode="json"),
    }


__all__ = [
    "EvaluationConfig",
    "EvaluationError",
    "EvaluatorProfile",
    "ProfileRuntime",
    "infer_wire_api",
    "load_evaluation_config",
    "profile_manifest",
    "requires_temperature_one",
    "resolve_credential",
    "wire_protocol_label",
]

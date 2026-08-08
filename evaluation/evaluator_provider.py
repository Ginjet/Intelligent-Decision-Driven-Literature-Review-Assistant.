"""OpenCode Go evaluator preflight and protocol-aware judge LLM construction.

Ragas is imported lazily so that the default Agent/PageIndex import graph and
the plain test suite never load it.  Only ``preflight``/``score`` paths build a
judge LLM.  The wire protocol is resolved from the profile (auto-inferred from
the model name unless explicitly set), and the matching SDK client +
Instructor adapter is selected for Chat Completions, Responses, or Messages.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from .config import (
    EvaluationError,
    EvaluatorProfile,
    infer_wire_api,
    resolve_credential,
    wire_protocol_label,
)


class PreflightError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _ProbeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool = True


def _effective_model(profile: EvaluatorProfile, model: str | None) -> str:
    return model or profile.model


def _resolved_protocol(profile: EvaluatorProfile, override_model: str | None = None) -> str:
    """Resolve the concrete wire protocol.

    An explicit ``wire_api`` always wins (the operator took responsibility for
    it).  Otherwise (``auto``) the protocol is inferred from the effective model
    -- the ``--evaluator-model`` override when given, else the profile model.
    """
    try:
        if profile.wire_api != "auto":
            return profile.wire_api
        effective = override_model or profile.model
        inferred = infer_wire_api(effective)
        if inferred is None:
            raise EvaluationError(
                f"Cannot infer the wire protocol for model '{effective}'. "
                "Set wire_api explicitly or use a known model name."
            )
        return inferred
    except EvaluationError as exc:
        raise PreflightError("unknown_wire_api", str(exc)) from exc


def build_judge_llm(
    profile: EvaluatorProfile,
    api_key: str,
    *,
    model: str | None = None,
    base_url: str | None = None,
    request_timeout_seconds: float | None = None,
):
    """Construct the protocol-aware Ragas LLM used by all four metrics."""
    from .llms import build_protocol_llm

    effective_model = _effective_model(profile, model)
    protocol = _resolved_protocol(profile, effective_model)
    return build_protocol_llm(
        protocol=protocol,
        model=effective_model,
        api_key=api_key,
        base_url=(base_url or profile.resolved_base_url()).rstrip("/"),
        temperature=profile.runtime.temperature,
        max_tokens=profile.runtime.max_tokens,
        request_timeout_seconds=(
            request_timeout_seconds or profile.runtime.request_timeout_seconds
        ),
    )


def static_preflight(profile: EvaluatorProfile, *, model: str | None = None) -> None:
    """Validate the parsed profile without any network call."""
    if profile.ragas_provider != "openai":
        raise PreflightError("unsupported_provider", "Only the OpenAI-compatible adapter is supported in v1.")
    if profile.adapter != "instructor":
        raise PreflightError("unsupported_adapter", "Only the Instructor adapter is supported in v1.")
    effective_model = _effective_model(profile, model)
    _resolved_protocol(profile, effective_model)
    if not effective_model.strip():
        raise PreflightError("empty_model", "The evaluator model is empty.")
    if not profile.base_url.startswith(("http://", "https://")):
        raise PreflightError("invalid_base_url", "The evaluator base URL must be HTTP(S).")


async def structured_probe(
    profile: EvaluatorProfile,
    api_key: str,
    *,
    model: str | None = None,
    base_url: str | None = None,
    request_timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """One minimal structured-output probe against the selected provider."""
    llm = build_judge_llm(
        profile,
        api_key,
        model=model,
        base_url=base_url,
        request_timeout_seconds=request_timeout_seconds,
    )
    try:
        result = await llm.agenerate("Respond with ok=true.", _ProbeResult)
    except Exception as exc:
        raise PreflightError(
            "preflight_request_failed",
            f"Structured-output preflight failed: {type(exc).__name__}: {exc}",
        ) from exc
    if not isinstance(result, _ProbeResult) or not result.ok:
        raise PreflightError(
            "preflight_invalid_result",
            "The evaluator did not return the expected structured result.",
        )
    protocol = _resolved_protocol(profile, _effective_model(profile, model))
    return {
        "model": model or profile.model,
        "base_url": (base_url or profile.resolved_base_url()).rstrip("/"),
        "protocol": protocol,
        "protocol_label": wire_protocol_label(protocol),
        "ok": True,
    }


def model_fingerprint(profile: EvaluatorProfile, *, model: str | None = None) -> dict[str, str]:
    """Stable, non-secret fingerprint of the evaluator model/wire config."""
    effective_model = _effective_model(profile, model)
    protocol = _resolved_protocol(profile, effective_model)
    return {
        "provider_id": profile.provider_id,
        "ragas_provider": profile.ragas_provider,
        "adapter": profile.adapter,
        "wire_api": profile.wire_api,
        "resolved_wire_api": protocol,
        "base_url": profile.resolved_base_url().rstrip("/"),
        "model": effective_model,
        "judge_tier": profile.judge_tier,
    }


async def run_preflight(
    profile: EvaluatorProfile,
    *,
    env_file: str | Path | None = None,
    model: str | None = None,
    base_url: str | None = None,
    request_timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Static checks plus one real structured probe; returns a redacted summary."""
    static_preflight(profile, model=model)
    api_key = resolve_credential(profile, env_file=env_file)
    probe = await structured_probe(
        profile,
        api_key,
        model=model,
        base_url=base_url,
        request_timeout_seconds=request_timeout_seconds,
    )
    return {
        "ok": True,
        "profile": profile.provider_id,
        "fingerprint": model_fingerprint(profile, model=model),
        "probe": probe,
    }


__all__ = [
    "PreflightError",
    "build_judge_llm",
    "model_fingerprint",
    "run_preflight",
    "static_preflight",
    "structured_probe",
]

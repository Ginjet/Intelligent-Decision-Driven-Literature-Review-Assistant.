"""Contract tests for evaluator protocol resolution (no network, no Ragas)."""

from __future__ import annotations

import pytest

from evaluation.config import EvaluatorProfile
from evaluation.evaluator_provider import (
    PreflightError,
    model_fingerprint,
    static_preflight,
)


def _profile(model: str = "deepseek-v4-pro", **overrides) -> EvaluatorProfile:
    return EvaluatorProfile(
        provider_id="opencode-go",
        base_url="https://opencode.ai/zen/go/v1",
        model=model,
        credential_env="OPENCODE_GO_API_KEY",
        **overrides,
    )


def test_static_preflight_resolves_known_model() -> None:
    static_preflight(_profile("deepseek-v4-pro"))  # should not raise
    static_preflight(_profile("gpt-5.6-luna"))
    static_preflight(_profile("qwen3.7-max"))


def test_static_preflight_rejects_unknown_auto_model() -> None:
    with pytest.raises(PreflightError, match="Cannot infer"):
        static_preflight(_profile("custom-model"))


def test_override_model_switches_protocol() -> None:
    # Profile model is chat (deepseek-v4-pro); override to a responses model
    # must resolve to responses, and to a messages model to messages.
    profile = _profile("deepseek-v4-pro")
    assert model_fingerprint(profile)["resolved_wire_api"] == "chat_completions"
    assert model_fingerprint(profile, model="gpt-5.6-luna")["resolved_wire_api"] == "responses"
    assert model_fingerprint(profile, model="qwen3.7-max")["resolved_wire_api"] == "messages"


def test_override_model_unknown_rejected() -> None:
    profile = _profile("deepseek-v4-pro")
    with pytest.raises(PreflightError, match="Cannot infer"):
        static_preflight(profile, model="custom-model")


def test_explicit_wire_api_ignores_inference() -> None:
    profile = _profile("custom-model", wire_api="responses")
    assert profile.resolved_wire_api() == "responses"
    static_preflight(profile)  # should not raise despite unknown model


def test_fingerprint_records_resolved_protocol_and_base_url() -> None:
    profile = _profile("gpt-5.6-luna")
    fingerprint = model_fingerprint(profile)
    assert fingerprint["resolved_wire_api"] == "responses"
    assert fingerprint["base_url"] == "https://opencode.ai/zen/go/v1"
    assert fingerprint["model"] == "gpt-5.6-luna"

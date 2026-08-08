"""Contract tests for the strict evaluation configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from evaluation.config import (
    EvaluationError,
    load_evaluation_config,
    profile_manifest,
    resolve_credential,
)


def _write_toml(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "eval.toml"
    path.write_text(content, encoding="utf-8")
    return path


VALID_TOML = """
active_profile = "smoke"

[profiles.smoke]
provider_id = "opencode-go"
ragas_provider = "openai"
adapter = "instructor"
wire_api = "chat_completions"
base_url = "https://opencode.ai/zen/go/v1"
model = "deepseek-v4-flash"
credential_env = "OPENCODE_GO_API_KEY"
judge_tier = "budget-smoke"

[profiles.smoke.runtime]
temperature = 0.0
request_timeout_seconds = 120
provider_retries = 2
"""


def test_profile_selection_and_defaults(tmp_path: Path) -> None:
    path = _write_toml(tmp_path, VALID_TOML)
    config = load_evaluation_config(path)
    profile = config.profile()
    assert profile.provider_id == "opencode-go"
    assert profile.ragas_provider == "openai"
    assert profile.adapter == "instructor"
    assert profile.wire_api == "chat_completions"
    assert profile.model == "deepseek-v4-flash"
    assert profile.judge_tier == "budget-smoke"
    assert profile.runtime.temperature == 0.0
    assert profile.runtime.max_tokens is None  # no explicit output cap by default
    assert profile.runtime.max_concurrency is None  # scoring is unlimited by default


def test_unknown_active_profile_rejected(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('active_profile = "smoke"', 'active_profile = "missing"'),
    )
    with pytest.raises(EvaluationError, match="Unknown active"):
        load_evaluation_config(path)


def test_unknown_profile_lookup_rejected(tmp_path: Path) -> None:
    config = load_evaluation_config(_write_toml(tmp_path, VALID_TOML))
    with pytest.raises(EvaluationError, match="Unknown evaluation profile"):
        config.profile("nope")


def test_secret_value_field_rejected(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('credential_env = "OPENCODE_GO_API_KEY"', 'credential_env = "OPENCODE_GO_API_KEY"\napi_key = "sk-secret"'),
    )
    with pytest.raises(EvaluationError, match="credential"):
        load_evaluation_config(path)


def test_protocol_mismatch_rejected(tmp_path: Path) -> None:
    # A bogus wire_api value is rejected by the strict model.
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('wire_api = "chat_completions"', 'wire_api = "bogus"'),
    )
    with pytest.raises(EvaluationError):
        load_evaluation_config(path)


def test_empty_model_rejected(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('model = "deepseek-v4-flash"', 'model = ""'),
    )
    with pytest.raises(EvaluationError):
        load_evaluation_config(path)


def test_env_file_does_not_override_process_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_evaluation_config(_write_toml(tmp_path, VALID_TOML))
    profile = config.profile()
    env_file = tmp_path / ".env.evaluation"
    env_file.write_text("OPENCODE_GO_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "from-process")
    assert resolve_credential(profile, env_file=env_file) == "from-process"


def test_env_file_fills_missing_process_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_evaluation_config(_write_toml(tmp_path, VALID_TOML))
    profile = config.profile()
    env_file = tmp_path / ".env.evaluation"
    env_file.write_text("OPENCODE_GO_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    assert resolve_credential(profile, env_file=env_file) == "from-file"


def test_missing_credential_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_evaluation_config(_write_toml(tmp_path, VALID_TOML))
    profile = config.profile()
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    with pytest.raises(EvaluationError, match="Missing API key"):
        resolve_credential(profile, env_file=None)


def test_profile_manifest_is_redacted(tmp_path: Path) -> None:
    config = load_evaluation_config(_write_toml(tmp_path, VALID_TOML))
    payload = profile_manifest(config.profile(), profile_name="smoke")
    serialized = str(payload)
    assert "OPENCODE_GO_API_KEY" in serialized  # env NAME is fine
    assert "sk-" not in serialized
    assert payload["model"] == "deepseek-v4-flash"
    assert payload["credential_present"] is False
    assert payload["resolved_wire_api"] == "chat_completions"


def test_wire_api_defaults_to_auto_and_resolves_by_model(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('wire_api = "chat_completions"\n', ""),
    )
    profile = load_evaluation_config(path).profile()
    assert profile.wire_api == "auto"
    assert profile.resolved_wire_api() == "chat_completions"  # deepseek-v4-flash


def test_auto_protocol_inference_by_model(tmp_path: Path) -> None:
    from evaluation.config import infer_wire_api

    assert infer_wire_api("deepseek-v4-pro") == "chat_completions"
    assert infer_wire_api("glm-5.1") == "chat_completions"
    assert infer_wire_api("kimi-k2.6") == "chat_completions"
    assert infer_wire_api("gpt-5.6-luna") == "responses"
    assert infer_wire_api("gpt-5.6-sol") == "responses"
    assert infer_wire_api("qwen3.7-max") == "messages"
    assert infer_wire_api("minimax-m3") == "messages"
    assert infer_wire_api("qwen3.6-plus") == "messages"
    assert infer_wire_api("unknown-model-x") is None


def test_unknown_model_with_auto_requires_explicit_wire_api(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('wire_api = "chat_completions"\n', "")
        .replace('model = "deepseek-v4-flash"', 'model = "custom-model"'),
    )
    profile = load_evaluation_config(path).profile()
    with pytest.raises(EvaluationError, match="Cannot infer"):
        profile.resolved_wire_api()


def test_explicit_wire_api_overrides_auto(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace('wire_api = "chat_completions"', 'wire_api = "responses"')
        .replace('model = "deepseek-v4-flash"', 'model = "gpt-5.6-luna"'),
    )
    profile = load_evaluation_config(path).profile()
    assert profile.resolved_wire_api() == "responses"


def test_responses_and_messages_protocols_are_accepted(tmp_path: Path) -> None:
    for wire_api in ("responses", "messages"):
        path = _write_toml(
            tmp_path,
            VALID_TOML.replace('wire_api = "chat_completions"', f'wire_api = "{wire_api}"'),
        )
        profile = load_evaluation_config(path).profile()
        assert profile.resolved_wire_api() == wire_api


def test_base_url_with_protocol_suffix_is_normalized(tmp_path: Path) -> None:
    path = _write_toml(
        tmp_path,
        VALID_TOML.replace(
            'base_url = "https://opencode.ai/zen/go/v1"',
            'base_url = "https://opencode.ai/zen/go/v1/chat/completions"',
        ),
    )
    profile = load_evaluation_config(path).profile()
    assert profile.resolved_base_url() == "https://opencode.ai/zen/go/v1"

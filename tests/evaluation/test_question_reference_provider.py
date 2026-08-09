from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pageindex_agent.config import ConfigError, load_agent_config
from evaluation.question_reference.dataset import (
    build_question_reference_inputs,
)
from evaluation.question_reference.provider import (
    load_question_reference_provider,
    profile_fingerprint,
)

from question_reference_fixtures import make_dataset, make_manifest


AGENT_TOML = """
active_profile = "opencode-deepseek-v4-flash"

[pageindex]
base_url = "http://127.0.0.1:8000"

[storage]
sqlite_path = ".local/runtime/agent/agent.db"

[runtime]
max_actions = 24

[profiles.opencode-deepseek-v4-flash]
provider = "openai-compatible"
model = "deepseek-v4-flash"
base_url = "https://opencode.ai/zen/go/v1"
wire_api = "responses"
credential_env = "DEEPSEEK_API_KEY"
structured_output = true
tool_calling = true
vision = false
reasoning_mode = "fast"
context_window_tokens = 1000000
cache_mode = "provider_default"
"""


class FakeTransport:
    def __init__(self):
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            parsed={
                "case_id": "Q0001",
                "decision": "unchanged",
                "candidate_question_zh": None,
                "referent_changes": [],
                "reason": "self-contained",
                "audit_findings": [],
            },
            request_id="req_1",
            usage={},
        )


def _inputs():
    dataset = make_dataset(case_count=3)
    manifest = make_manifest(case_count=3)
    return build_question_reference_inputs(dataset, manifest)


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "agent.toml"
    path.write_text(AGENT_TOML, encoding="utf-8")
    return path


def test_provider_reuses_agent_profile_and_distinct_schemas(tmp_path):
    config_path = _write_config(tmp_path)
    transport = FakeTransport()
    provider, snapshot = load_question_reference_provider(
        config_path,
        api_key="test-key",
        transport=transport,
    )

    assert provider.profile.model == "deepseek-v4-flash"
    assert provider.profile.base_url == "https://opencode.ai/zen/go/v1"
    assert provider.profile.wire_api == "responses"
    assert provider.profile.credential_env == "DEEPSEEK_API_KEY"
    assert snapshot["profile_name"] == "opencode-deepseek-v4-flash"
    assert snapshot["credential_present"] is False
    assert "test-key" not in json.dumps(snapshot)

    first = _inputs()[0]
    provider.rewrite(question_input=first)
    provider.validate(
        question_input=first,
        candidate_question_zh=first.original_question_zh,
        decision="unchanged",
        reason="self-contained",
        referent_changes=[],
    )
    assert transport.calls[0]["schema_name"] == "question_reference_rewrite_decision"
    assert transport.calls[1]["schema_name"] == "question_reference_validation_decision"
    assert transport.calls[0]["schema"] is not transport.calls[1]["schema"]


def test_missing_api_key_fails_without_secret(tmp_path):
    config_path = _write_config(tmp_path)
    with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
        load_question_reference_provider(config_path)


def test_profile_fingerprint_is_stable_and_contains_no_key(tmp_path):
    config_path = _write_config(tmp_path)
    config = load_agent_config(config_path)
    profile = config.profile("opencode-deepseek-v4-flash")
    first = profile_fingerprint(profile)
    second = profile_fingerprint(profile)
    assert first == second
    assert "sk-" not in first

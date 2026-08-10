from __future__ import annotations

from pathlib import Path
import os

import pytest
from pydantic import ValidationError

from pageindex_agent.config import (
    ConfigError,
    ModelProfile,
    RuntimeConfig,
    load_agent_config,
)


@pytest.fixture(autouse=True)
def _clear_project_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("PAGEINDEX_") or name in {
            "OPENAI_API_BASE",
            "OPENAI_BASE_URL",
            "OPENAI_API_KEY",
            "DEEPSEEK_API_KEY",
            "HF_TOKEN",
        }:
            monkeypatch.delenv(name, raising=False)


def _write_config(path: Path) -> None:
    path.write_text(
        """
active_profile = "test"

[pageindex]
base_url = "http://127.0.0.1:8000"

[storage]
sqlite_path = ".local/runtime/test-agent.db"

[profiles.test]
provider = "openai-compatible"
model = "test-model"
base_url = "https://provider.test/v1"
wire_api = "chat_completions"
credential_env = "TEST_AGENT_KEY"
structured_output = true
tool_calling = true
vision = false
""".strip(),
        encoding="utf-8",
    )


def test_model_profile_accepts_reasoning_effort():
    profile = ModelProfile(model="test-model", reasoning_effort="xhigh")

    assert profile.reasoning_effort == "xhigh"


def test_agent_uses_selected_environment_snapshot_and_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "pageindex-agent.toml"
    _write_config(config_path)
    (tmp_path / ".env").write_text(
        "TEST_AGENT_KEY=legacy-secret\nPAGEINDEX_API_BASE_URL=http://legacy.test\n",
        encoding="utf-8",
    )
    selected = tmp_path / ".env.pageindex"
    selected.write_text(
        "TEST_AGENT_KEY=selected-secret\n"
        "PAGEINDEX_API_BASE_URL=http://selected.test/\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(selected))

    config = load_agent_config(config_path)
    selected.write_text(
        "TEST_AGENT_KEY=changed-secret\nPAGEINDEX_API_BASE_URL=http://changed.test\n",
        encoding="utf-8",
    )

    assert config.api_key() == "selected-secret"
    assert config.pageindex.base_url == "http://selected.test"


def test_agent_missing_selected_environment_does_not_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "pageindex-agent.toml"
    _write_config(config_path)
    (tmp_path / ".env").write_text("TEST_AGENT_KEY=legacy-secret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(tmp_path / "missing.env.pageindex"))

    with pytest.raises(ConfigError, match="missing.env.pageindex"):
        load_agent_config(config_path)


def test_agent_explicit_mapping_does_not_read_any_dotenv(tmp_path: Path) -> None:
    config_path = tmp_path / "pageindex-agent.toml"
    _write_config(config_path)
    (tmp_path / ".env").write_text("TEST_AGENT_KEY=file-secret\n", encoding="utf-8")

    config = load_agent_config(
        config_path,
        environ={
            "TEST_AGENT_KEY": "mapping-secret",
            "PAGEINDEX_API_BASE_URL": "http://mapping.test/",
        },
    )

    assert config.api_key() == "mapping-secret"
    assert config.pageindex.base_url == "http://mapping.test"


def test_agent_empty_captured_snapshot_does_not_read_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "pageindex-agent.toml"
    _write_config(config_path)
    (tmp_path / ".env").write_text(
        "TEST_AGENT_KEY=file-secret\n",
        encoding="utf-8",
    )
    config = load_agent_config(
        config_path,
        environ={"TEST_AGENT_KEY": "initial-secret"},
    )
    config._environment_snapshot = {}
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ConfigError, match="Missing API key"):
        config.api_key()


def test_agent_default_config_uses_config_directory_and_local_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _write_config(config_dir / "agent.toml")
    (tmp_path / ".env.local").write_text(
        "TEST_AGENT_KEY=local-secret\n"
        "PAGEINDEX_API_BASE_URL=http://local.test/\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    config = load_agent_config()

    assert config.api_key() == "local-secret"
    assert config.pageindex.base_url == "http://local.test"


def test_agent_runtime_rejects_legacy_search_degradation_option():
    with pytest.raises(ValidationError):
        RuntimeConfig.model_validate({"allow_degraded_search": True})

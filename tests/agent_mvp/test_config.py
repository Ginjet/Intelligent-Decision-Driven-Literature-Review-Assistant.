import os
from pathlib import Path

import pytest

from examples.react_agent.config import ConfigError, load_agent_config


@pytest.fixture(autouse=True)
def _isolate_pageindex_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep repository-local defaults from leaking into temporary config tests."""

    for name in tuple(os.environ):
        if name.startswith("PAGEINDEX_"):
            monkeypatch.delenv(name, raising=False)


def test_load_agent_config_reads_toml_and_api_key(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
model = "gpt-5.5"
base_url = "https://proxy.example/v1"
wire_api = "chat_completions"
reasoning_effort = "xhigh"
store = false
api_key_env = "TEST_AGENT_KEY"

[model.capabilities]
tool_calling = true
vision = true

[pageindex]
base_url = "http://127.0.0.1:8000"
timeout_seconds = 30

[runtime]
max_agent_actions = 12
max_no_progress_actions = 3
candidate_batch_size = 5

[trace]
console_detail = "summary"
save_json = true
output_dir = ".local/agent-runs"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_AGENT_KEY", "secret-value")

    config = load_agent_config(path)

    assert config.model.model == "gpt-5.5"
    assert config.model.api_key == "secret-value"
    assert config.model.vision is True
    assert config.model.timeout_seconds == 300
    assert config.runtime.max_agent_actions == 12
    assert config.trace.save_json is True
    assert config.trace.output_dir == Path(".local/agent-runs")


def test_load_agent_config_rejects_missing_api_key(tmp_path: Path) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        "[model]\nmodel='m'\nbase_url='https://example/v1'\n"
        "wire_api='chat_completions'\napi_key_env='MISSING_AGENT_KEY'\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="MISSING_AGENT_KEY"):
        load_agent_config(path, environ={})


def test_load_agent_config_reads_adjacent_dotenv(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        "[model]\nmodel='m'\nbase_url='https://example/v1'\n"
        "wire_api='chat_completions'\napi_key_env='DOTENV_AGENT_KEY'\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "DOTENV_AGENT_KEY=dotenv-secret\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DOTENV_AGENT_KEY", raising=False)

    config = load_agent_config(path)

    assert config.model.api_key == "dotenv-secret"


def test_process_environment_overrides_adjacent_dotenv(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        "[model]\nmodel='m'\nbase_url='https://example/v1'\n"
        "wire_api='chat_completions'\napi_key_env='DOTENV_AGENT_KEY'\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "DOTENV_AGENT_KEY=dotenv-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DOTENV_AGENT_KEY", "process-secret")

    config = load_agent_config(path)

    assert config.model.api_key == "process-secret"


def test_load_agent_config_selects_active_model_profile(tmp_path: Path) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
active_profile = "deepseek"

[model.profiles.gpt]
model = "gpt-5.5"
base_url = "https://api.openai.com/v1"
wire_api = "chat_completions"
api_key_env = "GPT_KEY"

[model.profiles.deepseek]
model = "deepseek-v4-pro"
base_url = "https://api.deepseek.com"
wire_api = "chat_completions"
thinking = "enabled"
reasoning_effort = "high"
api_key_env = "DEEPSEEK_KEY"

[pageindex]
base_url = "http://127.0.0.1:8000"
""".strip(),
        encoding="utf-8",
    )

    config = load_agent_config(path, environ={"DEEPSEEK_KEY": "deepseek-secret"})

    assert config.model.model == "deepseek-v4-pro"
    assert config.model.base_url == "https://api.deepseek.com"
    assert config.trace.output_dir == Path(".local/agent-runs")
    assert config.model.api_key == "deepseek-secret"
    assert config.model.structured_output == "json_schema"


def test_load_agent_config_rejects_mixed_flat_and_profile_settings(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
active_profile = "gpt"
model = "gpt-5.5"

[model.profiles.gpt]
model = "gpt-5.5"
base_url = "https://api.openai.com/v1"
wire_api = "chat_completions"
api_key_env = "GPT_KEY"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="cannot be combined"):
        load_agent_config(path, environ={"GPT_KEY": "secret"})


def test_load_agent_config_rejects_unknown_active_profile(tmp_path: Path) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
active_profile = "missing"

[model.profiles.gpt]
model = "gpt-5.5"
base_url = "https://api.openai.com/v1"
wire_api = "chat_completions"
api_key_env = "GPT_KEY"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="Unknown active model profile"):
        load_agent_config(path, environ={"GPT_KEY": "secret"})


def test_profile_config_can_share_capabilities_with_profile_override(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
active_profile = "deepseek"

[model.capabilities]
tool_calling = true
vision = true

[model.profiles.deepseek]
model = "deepseek/deepseek-v4-flash"
base_url = "https://api.deepseek.com"
wire_api = "chat_completions"
api_key_env = "DEEPSEEK_KEY"

[model.profiles.deepseek.capabilities]
vision = false

[pageindex]
base_url = "http://127.0.0.1:8000"
""".strip(),
        encoding="utf-8",
    )

    config = load_agent_config(path, environ={"DEEPSEEK_KEY": "secret"})

    assert config.model.tool_calling is True
    assert config.model.vision is False


def test_load_agent_config_reads_profile_structured_output(tmp_path: Path) -> None:
    path = tmp_path / "agent.toml"
    path.write_text(
        """
[model]
active_profile = "deepseek"

[model.profiles.deepseek]
model = "deepseek/deepseek-v4-flash"
base_url = "https://api.deepseek.com"
wire_api = "chat_completions"
api_key_env = "DEEPSEEK_KEY"
structured_output = "json_object"
timeout_seconds = 240
""".strip(),
        encoding="utf-8",
    )

    config = load_agent_config(path, environ={"DEEPSEEK_KEY": "secret"})

    assert config.model.structured_output == "json_object"
    assert config.model.timeout_seconds == 240
    assert config.model.thinking is None


def test_load_agent_config_reads_unified_project_toml(tmp_path: Path) -> None:
    path = tmp_path / "pageindex.toml"
    path.write_text(
        """
config_version = 1

[agent.model]
active_profile = "gpt"

[agent.model.profiles.gpt]
model = "gpt-5.5"
base_url = "https://api.openai.com/v1"
wire_api = "chat_completions"
api_key_env = "OPENAI_API_KEY"

[agent.pageindex]
base_url = "http://127.0.0.1:8000"

[pageindex.parser]
pdf_parser = "native"
""".strip(),
        encoding="utf-8",
    )

    config = load_agent_config(path, environ={"OPENAI_API_KEY": "secret"})

    assert config.model.model == "gpt-5.5"
    assert config.pageindex.base_url == "http://127.0.0.1:8000"


def test_agent_environment_overrides_unified_profile_and_endpoint(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pageindex.toml"
    path.write_text(
        """
[agent.model]
active_profile = "gpt"

[agent.model.profiles.gpt]
model = "gpt-5.5"
base_url = "https://api.openai.com/v1"
wire_api = "chat_completions"
api_key_env = "OPENAI_API_KEY"

[agent.model.profiles.deepseek]
model = "deepseek/deepseek-v4-flash"
base_url = "https://api.deepseek.com"
wire_api = "chat_completions"
api_key_env = "DEEPSEEK_API_KEY"
""".strip(),
        encoding="utf-8",
    )

    config = load_agent_config(
        path,
        environ={
            "PAGEINDEX_AGENT_PROFILE": "deepseek",
            "PAGEINDEX_AGENT_MODEL": "deepseek/deepseek-chat",
            "PAGEINDEX_API_BASE_URL": "http://localhost:9000/",
            "DEEPSEEK_API_KEY": "secret",
        },
    )

    assert config.model.model == "deepseek/deepseek-chat"
    assert config.model.base_url == "https://api.deepseek.com"
    assert config.pageindex.base_url == "http://localhost:9000"


def test_agent_default_config_path_can_come_from_shared_dotenv(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "custom.toml"
    path.write_text(
        """
[agent.model]
model = "m"
base_url = "https://example.test/v1"
wire_api = "chat_completions"
api_key_env = "TEST_KEY"
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / ".env.local").write_text(
        "PAGEINDEX_CONFIG_FILE=config/custom.toml\n",
        encoding="utf-8",
    )
    (config_dir / ".env").write_text("TEST_KEY=secret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PAGEINDEX_CONFIG_FILE", raising=False)
    monkeypatch.delenv("TEST_KEY", raising=False)

    config = load_agent_config()

    assert config.model.model == "m"
    assert config.model.api_key == "secret"

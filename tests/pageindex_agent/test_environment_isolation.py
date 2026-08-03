from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pageindex_environment import launcher
from pageindex_environment.launcher import build_isolated_environment


def _run_config_probe(
    code: str,
    config_path: Path,
    *,
    environment: dict[str, str],
    cwd: Path,
) -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, "-c", code, str(config_path)],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_launcher_removes_inherited_project_conflicts(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.pageindex"
    env_file.write_text(
        "PAGEINDEX_WORKSPACE=selected-workspace\n"
        "OPENAI_API_KEY=selected-key\n"
        "MINERU_DEVICE_MODE=cpu\n",
        encoding="utf-8",
    )
    inherited = {
        "PATH": "system-path",
        "PAGEINDEX_WORKSPACE": "legacy-workspace",
        "PAGEINDEX_ENV_FILE": "legacy.env",
        "OPENAI_API_KEY": "legacy-key",
        "MINERU_DEVICE_MODE": "cuda",
    }

    child = build_isolated_environment(env_file, inherited=inherited)

    assert child["PATH"] == "system-path"
    assert child["PAGEINDEX_WORKSPACE"] == "selected-workspace"
    assert child["OPENAI_API_KEY"] == "selected-key"
    assert child["MINERU_DEVICE_MODE"] == "cpu"
    assert child["PAGEINDEX_ENV_FILE"] == str(env_file.resolve())


def test_launcher_returns_child_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env.pageindex"
    env_file.write_text("PAGEINDEX_WORKSPACE=selected-workspace\n", encoding="utf-8")

    class CompletedProcess:
        pid = 1234

        def poll(self) -> int:
            return 17

        def wait(self) -> int:
            return 17

    process = CompletedProcess()
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *args, **kwargs: process)

    assert launcher._run(["service"], env_file=str(env_file), repo_root=tmp_path) == 17


def test_launcher_terminates_process_tree_on_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env.pageindex"
    env_file.write_text("PAGEINDEX_WORKSPACE=selected-workspace\n", encoding="utf-8")

    class InterruptedProcess:
        pid = 1234

        def poll(self) -> None:
            return None

        def wait(self) -> int:
            raise KeyboardInterrupt

    process = InterruptedProcess()
    terminated: list[object] = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(
        launcher,
        "_terminate_process_tree",
        lambda value: terminated.append(value),
    )

    assert launcher._run(["service"], env_file=str(env_file), repo_root=tmp_path) == 130
    assert terminated == [process]


def test_subprocess_reads_only_selected_environment(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.pageindex"
    env_file.write_text(
        "PAGEINDEX_SENTINEL=selected\nPAGEINDEX_WORKSPACE=selected-workspace\n",
        encoding="utf-8",
    )
    child = build_isolated_environment(
        env_file,
        inherited={
            "PAGEINDEX_SENTINEL": "legacy",
            "PAGEINDEX_WORKSPACE": "legacy-workspace",
            "PATH": str(Path(sys.executable).parent),
        },
    )
    code = (
        "from pageindex_environment import load_environment; "
        "env=load_environment(); "
        "print(env['PAGEINDEX_SENTINEL'] + '|' + env['PAGEINDEX_WORKSPACE'])"
    )

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=child,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "selected|selected-workspace"


def test_legacy_backend_and_formal_agent_config_processes_are_isolated(
    tmp_path: Path,
) -> None:
    legacy_config = tmp_path / "legacy-agent.toml"
    legacy_config.write_text(
        """
[model]
model = "legacy-model"
base_url = "https://legacy-provider.test/v1"
wire_api = "chat_completions"
api_key_env = "LEGACY_AGENT_KEY"

[pageindex]
base_url = "http://config-default.test"
""".strip(),
        encoding="utf-8",
    )
    backend_config = tmp_path / "pageindex.toml"
    backend_config.write_text(
        "[pageindex.parser]\npdf_parser = 'native'\n",
        encoding="utf-8",
    )
    formal_config = tmp_path / "pageindex-agent.toml"
    formal_config.write_text(
        """
active_profile = "test"

[pageindex]
base_url = "http://config-default.test"

[storage]
sqlite_path = ".local/runtime/test-agent.db"

[profiles.test]
provider = "openai-compatible"
model = "formal-model"
base_url = "https://formal-provider.test/v1"
wire_api = "chat_completions"
credential_env = "FORMAL_AGENT_KEY"
structured_output = true
tool_calling = true
vision = false
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "PAGEINDEX_AGENT_SENTINEL=legacy\n"
        "PAGEINDEX_API_BASE_URL=http://shared-backend.test\n"
        "LEGACY_AGENT_KEY=legacy-secret\n",
        encoding="utf-8",
    )
    selected = tmp_path / ".env.pageindex"
    selected.write_text(
        "PAGEINDEX_SENTINEL=selected\n"
        "PAGEINDEX_API_BASE_URL=http://shared-backend.test\n"
        "PAGEINDEX_WORKSPACE=selected-workspace\n"
        "FORMAL_AGENT_KEY=formal-secret\n",
        encoding="utf-8",
    )

    inherited = dict(os.environ)
    inherited.update(
        {
            "PAGEINDEX_AGENT_SENTINEL": "inherited-legacy",
            "PAGEINDEX_SENTINEL": "inherited-selected",
            "PAGEINDEX_WORKSPACE": "inherited-workspace",
        }
    )
    selected_environment = build_isolated_environment(
        selected,
        inherited=inherited,
    )
    legacy_environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("PAGEINDEX_")
    }
    legacy_environment["PYTHONDONTWRITEBYTECODE"] = "1"

    legacy = _run_config_probe(
        """
import json
import sys
from pathlib import Path
from examples.react_agent.config import _load_environment, load_agent_config

source = Path(sys.argv[1])
environment = _load_environment(source)
config = load_agent_config(source)
print(json.dumps({
    "legacy_sentinel": environment.get("PAGEINDEX_AGENT_SENTINEL"),
    "selected_sentinel": environment.get("PAGEINDEX_SENTINEL"),
    "api_base_url": config.pageindex.base_url,
    "credential_present": bool(config.model.api_key),
}))
""".strip(),
        legacy_config,
        environment=legacy_environment,
        cwd=tmp_path,
    )
    backend = _run_config_probe(
        """
import json
import sys
from pathlib import Path
from index_tree.config import load_project_environment, load_settings

source = Path(sys.argv[1])
environment = load_project_environment(config_path=source)
settings = load_settings(default_path=source)
print(json.dumps({
    "legacy_sentinel": environment.get("PAGEINDEX_AGENT_SENTINEL"),
    "selected_sentinel": environment.get("PAGEINDEX_SENTINEL"),
    "api_base_url": environment.get("PAGEINDEX_API_BASE_URL"),
    "workspace": environment.get("PAGEINDEX_WORKSPACE"),
    "pdf_parser": settings.pdf_parser,
}))
""".strip(),
        backend_config,
        environment=selected_environment,
        cwd=tmp_path,
    )
    formal = _run_config_probe(
        """
import json
import sys
from pathlib import Path
from pageindex_agent.config import load_agent_config
from pageindex_environment import load_environment

config = load_agent_config(Path(sys.argv[1]))
environment = load_environment()
print(json.dumps({
    "legacy_sentinel": environment.get("PAGEINDEX_AGENT_SENTINEL"),
    "selected_sentinel": environment.get("PAGEINDEX_SENTINEL"),
    "api_base_url": config.pageindex.base_url,
    "credential_present": bool(config.api_key()),
    "owns_workspace": "workspace" in config.model_dump(mode="json"),
}))
""".strip(),
        formal_config,
        environment=selected_environment,
        cwd=tmp_path,
    )

    assert legacy == {
        "legacy_sentinel": "legacy",
        "selected_sentinel": None,
        "api_base_url": "http://shared-backend.test",
        "credential_present": True,
    }
    assert backend == {
        "legacy_sentinel": None,
        "selected_sentinel": "selected",
        "api_base_url": "http://shared-backend.test",
        "workspace": "selected-workspace",
        "pdf_parser": "native",
    }
    assert formal == {
        "legacy_sentinel": None,
        "selected_sentinel": "selected",
        "api_base_url": "http://shared-backend.test",
        "credential_present": True,
        "owns_workspace": False,
    }

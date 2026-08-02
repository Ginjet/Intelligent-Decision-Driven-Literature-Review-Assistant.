from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from index_tree.api.app import create_app
from index_tree.config import load_project_environment, load_settings
from index_tree.infrastructure.search.semantic import resolve_ollama_base_url
from pageindex_environment import environment_scope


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


def test_explicit_environment_file_wins_without_root_dotenv_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pageindex.toml").write_text(
        "[pageindex.parser]\npdf_parser = 'native'\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "PAGEINDEX_SENTINEL=legacy\nPAGEINDEX_PDF_PARSER=mineru\n",
        encoding="utf-8",
    )
    selected = tmp_path / ".env.pageindex"
    selected.write_text(
        "PAGEINDEX_SENTINEL=pageindex\nPAGEINDEX_PDF_PARSER=native\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(selected))

    environment = load_project_environment()
    settings = load_settings()

    assert environment["PAGEINDEX_SENTINEL"] == "pageindex"
    assert environment["PAGEINDEX_PDF_PARSER"] == "native"
    assert settings.pdf_parser == "native"


def test_selected_environment_file_missing_fails_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("PAGEINDEX_SENTINEL=legacy\n", encoding="utf-8")
    missing = tmp_path / "missing.env.pageindex"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(missing))

    with pytest.raises(ValueError, match="missing.env.pageindex"):
        load_project_environment()


def test_selected_environment_file_with_invalid_dotenv_syntax_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = tmp_path / ".env.pageindex"
    selected.write_text("not an assignment\n", encoding="utf-8")
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(selected))

    with pytest.raises(ValueError, match="Could not parse environment file"):
        load_project_environment()


def test_explicit_mapping_is_the_only_environment_input(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PAGEINDEX_SENTINEL=file\n", encoding="utf-8")

    environment = load_project_environment(
        config_path=tmp_path / "pageindex.toml",
        environ={
            "PAGEINDEX_ENV_FILE": str(tmp_path / "missing.env"),
            "PAGEINDEX_SENTINEL": "mapping",
        },
    )

    assert environment == {
        "PAGEINDEX_ENV_FILE": str(tmp_path / "missing.env"),
        "PAGEINDEX_SENTINEL": "mapping",
    }


def test_process_environment_overrides_selected_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = tmp_path / ".env.pageindex"
    selected.write_text("PAGEINDEX_SENTINEL=dotenv\n", encoding="utf-8")
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(selected))
    monkeypatch.setenv("PAGEINDEX_SENTINEL", "process")

    assert load_project_environment()["PAGEINDEX_SENTINEL"] == "process"


def test_backend_settings_use_selected_environment_for_config_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pageindex.toml").write_text(
        "[pageindex.parser]\npdf_parser = 'native'\n",
        encoding="utf-8",
    )
    selected = tmp_path / ".env.pageindex"
    selected.write_text(
        "PAGEINDEX_PDF_PARSER=auto\nPAGEINDEX_RERANKER_PROVIDER=none\n"
        "PAGEINDEX_RERANKER_REQUIRED=false\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAGEINDEX_ENV_FILE", str(selected))

    settings = load_settings()

    assert load_project_environment()["PAGEINDEX_RERANKER_PROVIDER"] == "none"
    assert settings.pdf_parser == "auto"
    assert settings.reranker_provider == "none"
    assert settings.reranker_required is False


def test_environment_loader_does_not_depend_on_test_process_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PAGEINDEX_ENV_FILE", raising=False)
    assert "PAGEINDEX_ENV_FILE" not in os.environ


def test_backend_lifespan_binds_runtime_environment_snapshot() -> None:
    class SnapshotProbeRuntime:
        environment = {"PAGEINDEX_SENTINEL": "captured"}
        observed_environment: dict[str, str] | None = None

        def preflight(self) -> None:
            self.observed_environment = load_project_environment()

    runtime = SnapshotProbeRuntime()
    app = create_app(runtime)

    @app.get("/environment-probe")
    async def environment_probe() -> dict[str, str]:
        environment = load_project_environment()
        return {"sentinel": environment["PAGEINDEX_SENTINEL"]}

    with TestClient(app) as http:
        assert runtime.observed_environment == runtime.environment
        assert http.get("/environment-probe").json() == {"sentinel": "captured"}


def test_ollama_endpoint_uses_active_environment_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PAGEINDEX_OLLAMA_BASE_URL", "http://process.test")

    with environment_scope(
        {"PAGEINDEX_OLLAMA_BASE_URL": "http://captured.test/"}
    ):
        assert resolve_ollama_base_url() == "http://captured.test"
        assert resolve_ollama_base_url("http://explicit.test/") == (
            "http://explicit.test"
        )

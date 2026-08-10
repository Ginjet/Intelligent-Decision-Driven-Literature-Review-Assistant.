from __future__ import annotations

import os
from pathlib import Path

import pytest

from index_tree.config import load_settings


@pytest.fixture(autouse=True)
def _isolate_pageindex_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep repository-local defaults from leaking into temporary config tests."""

    aliases = {"OPENAI_API_BASE", "OPENAI_BASE_URL"}
    for name in tuple(os.environ):
        if name.startswith("PAGEINDEX_") or name in aliases:
            monkeypatch.delenv(name, raising=False)


def test_toml_defaults_are_not_replaced_by_hidden_overrides(tmp_path: Path) -> None:
    path = tmp_path / "pageindex.toml"
    path.write_text(
        """
[pageindex.search.reranker]
provider = "none"
required = false
allow_degraded = true
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(default_path=path, environ={})

    assert settings.reranker_provider == "none"
    assert settings.reranker_required is False
    assert settings.allow_degraded is True


def test_project_toml_loads_complete_bm25_defaults() -> None:
    settings = load_settings(environ={})

    assert settings.search_title_weight == 3
    assert settings.search_title_path_weight == 2
    assert settings.search_default_weight == 1
    assert settings.search_candidate_multiplier == 5
    assert settings.search_candidate_min == 50
    assert settings.search_rrf_k == 60
    assert settings.search_snippet_max_chars == 1000
    assert settings.search_snippet_max_fragments == 2


def test_shared_dotenv_overrides_toml(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "pageindex.toml"
    path.write_text(
        """
[pageindex.parser]
pdf_parser = "native"
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "PAGEINDEX_PDF_PARSER=mineru\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("PAGEINDEX_PDF_PARSER", raising=False)

    settings = load_settings(default_path=path)

    assert settings.pdf_parser == "mineru"


def test_default_backend_config_uses_current_project_files(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "backend.toml").write_text(
        """
[pageindex.parser]
pdf_parser = "native"
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / ".env.local").write_text(
        "PAGEINDEX_PDF_PARSER=mineru\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PAGEINDEX_CONFIG_FILE", raising=False)
    monkeypatch.delenv("PAGEINDEX_PDF_PARSER", raising=False)

    settings = load_settings()

    assert settings.pdf_parser == "mineru"


def test_backend_config_path_can_come_from_shared_dotenv(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "custom.toml").write_text(
        """
[pageindex.parser]
pdf_parser = "mineru"
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text(
        "PAGEINDEX_CONFIG_FILE=config/custom.toml\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PAGEINDEX_CONFIG_FILE", raising=False)

    settings = load_settings()

    assert settings.pdf_parser == "mineru"


def test_capability_environment_overrides_are_typed() -> None:
    settings = load_settings(
        environ={
            "PAGEINDEX_PDF_PARSER": "mineru",
            "PAGEINDEX_MINERU_BACKEND": "pipeline",
            "PAGEINDEX_MINERU_HYBRID_BATCH_RATIO": "4",
            "PAGEINDEX_EMBEDDING_PROVIDER": "ollama",
            "PAGEINDEX_EMBEDDING_MODEL": "test-embedding",
            "PAGEINDEX_EMBEDDING_ENDPOINT": "http://embedding.test/v1/",
            "PAGEINDEX_EMBEDDING_DIMENSIONS": "768",
            "PAGEINDEX_EMBEDDING_TIMEOUT": "12.5",
            "PAGEINDEX_EMBEDDING_BATCH_SIZE": "8",
            "PAGEINDEX_LLM_TIMEOUT": "240.5",
            "PAGEINDEX_FAISS_DEVICE": "cpu",
            "PAGEINDEX_RERANKER_PROVIDER": "none",
            "PAGEINDEX_RERANKER_REQUIRED": "false",
            "PAGEINDEX_RERANKER_MAX_LENGTH": "512",
            "PAGEINDEX_RERANKER_BATCH_SIZE": "2",
            "PAGEINDEX_RERANKER_CANDIDATES": "20",
            "PAGEINDEX_ALLOW_DEGRADED": "true",
        }
    )

    assert settings.pdf_parser == "mineru"
    assert settings.mineru_hybrid_batch_ratio == 4
    assert settings.embedding_endpoint == "http://embedding.test/v1"
    assert settings.embedding_dimensions == 768
    assert settings.embedding_timeout == 12.5
    assert settings.embedding_batch_size == 8
    assert settings.llm_timeout == 240.5
    assert settings.reranker_provider == "none"
    assert settings.reranker_required is False
    assert settings.reranker_max_length == 512
    assert settings.reranker_batch_size == 2
    assert settings.reranker_candidates == 20
    assert settings.allow_degraded is True


def test_explicit_mapping_wins_over_environment() -> None:
    settings = load_settings(
        {"pdf_parser": "native"},
        environ={"PAGEINDEX_PDF_PARSER": "mineru"},
    )

    assert settings.pdf_parser == "native"


def test_invalid_float_environment_value_is_rejected() -> None:
    with pytest.raises(
        ValueError,
        match="PAGEINDEX_EMBEDDING_TIMEOUT must be a number",
    ):
        load_settings(environ={"PAGEINDEX_EMBEDDING_TIMEOUT": "slow"})

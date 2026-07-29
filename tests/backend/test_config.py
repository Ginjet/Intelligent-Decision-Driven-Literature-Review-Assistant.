from __future__ import annotations

import pytest

import index_tree.config as config_module
from index_tree.config import load_settings


def test_yaml_defaults_are_not_replaced_by_hidden_overrides(monkeypatch) -> None:
    monkeypatch.setattr(
        config_module,
        "_load_yaml",
        lambda _path: {
            "reranker_provider": "none",
            "reranker_required": False,
            "allow_degraded": True,
        },
    )

    settings = load_settings(environ={})

    assert settings.reranker_provider == "none"
    assert settings.reranker_required is False
    assert settings.allow_degraded is True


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

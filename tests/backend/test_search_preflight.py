from __future__ import annotations

import logging

import pytest

from index_tree.config import BackendSettings
from index_tree.infrastructure.search.coordinator import (
    CandidateRuntimePreflightError,
    CandidateRuntimeProvider,
)
from index_tree.infrastructure.search.reranker import Qwen3TransformersReranker
from index_tree.infrastructure.workspace_store import WorkspaceStore


class _ReadyReranker:
    def __init__(self) -> None:
        self.ready_calls = 0
        self.closed = False

    def ensure_ready(self) -> dict[str, object]:
        self.ready_calls += 1
        return {"action": "loaded"}

    def resource_metrics(self) -> dict[str, object]:
        return {"loaded": True, "runtime_device": "cpu"}

    def close(self) -> dict[str, object]:
        self.closed = True
        return {"closed": True}


class _FailingReranker(_ReadyReranker):
    def ensure_ready(self) -> dict[str, object]:
        self.ready_calls += 1
        raise RuntimeError("synthetic preflight failure")


def _settings(*, required: bool = True) -> BackendSettings:
    return BackendSettings(
        embedding_provider="none",
        reranker_required=required,
    )


def test_preflight_loads_reranker_once(tmp_path) -> None:
    reranker = _ReadyReranker()
    provider = CandidateRuntimeProvider(
        WorkspaceStore(tmp_path / "workspace"),
        settings=_settings(),
        reranker_factory=lambda: reranker,
    )

    first = provider.preflight()
    second = provider.preflight()

    assert reranker.ready_calls == 1
    assert first == second
    assert first["reranker"]["status"] == "ready"
    assert first["reranker"]["resource_metrics"]["loaded"] is True
    provider.close()
    assert reranker.closed is True


def test_required_reranker_preflight_preserves_failure(tmp_path, caplog) -> None:
    reranker = _FailingReranker()
    provider = CandidateRuntimeProvider(
        WorkspaceStore(tmp_path / "workspace"),
        settings=_settings(),
        reranker_factory=lambda: reranker,
    )

    with caplog.at_level(logging.ERROR), pytest.raises(
        CandidateRuntimePreflightError,
        match="synthetic preflight failure",
    ) as captured:
        provider.preflight()

    assert isinstance(captured.value.__cause__, RuntimeError)
    assert provider.initialization_failures == {
        "reranker_preflight": {
            "error_type": "RuntimeError",
            "message": "synthetic preflight failure",
        }
    }
    assert "component=reranker_preflight" in caplog.text
    assert reranker.closed is True
    provider.close()


def test_optional_reranker_preflight_reports_degradation(tmp_path) -> None:
    provider = CandidateRuntimeProvider(
        WorkspaceStore(tmp_path / "workspace"),
        settings=_settings(required=False),
        reranker_factory=_FailingReranker,
    )

    diagnostics = provider.preflight()

    assert diagnostics["reranker"]["status"] == "unavailable"
    assert diagnostics["reranker"]["failures"]["reranker_preflight"][
        "error_type"
    ] == "RuntimeError"
    provider.close()


def test_reranker_prefers_exact_cached_snapshot(monkeypatch) -> None:
    calls = []

    def fake_snapshot_download(**kwargs):
        calls.append(kwargs)
        return "cached-snapshot"

    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_snapshot_download)

    source, local_only = Qwen3TransformersReranker._resolve_pretrained_source(
        "owner/model",
        "fixed-revision",
    )

    assert source == "cached-snapshot"
    assert local_only is True
    assert calls == [
        {
            "repo_id": "owner/model",
            "revision": "fixed-revision",
            "local_files_only": True,
        }
    ]


def test_reranker_uses_model_id_when_cache_is_missing(monkeypatch) -> None:
    def missing_snapshot(**_kwargs):
        raise FileNotFoundError("not cached")

    monkeypatch.setattr("huggingface_hub.snapshot_download", missing_snapshot)

    source, local_only = Qwen3TransformersReranker._resolve_pretrained_source(
        "owner/model",
        "fixed-revision",
    )

    assert source == "owner/model"
    assert local_only is False

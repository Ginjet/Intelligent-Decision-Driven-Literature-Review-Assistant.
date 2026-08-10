from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from index_tree.api.app import create_app
from index_tree.domain.candidates import SearchRequest
from index_tree.infrastructure.search.bm25 import SearchUnavailableError
from index_tree.infrastructure.search.candidate_pool import (
    CandidateSearchError,
    CandidateSearchRuntime,
)
from index_tree.infrastructure.search.dense import DenseIndexError
from index_tree.services.retrieval_service import RetrievalService
from scripts.verify_agent_dual_query_fusion_browser import (
    _audit_backend_search,
    _check_audit,
)


REVISION = "sha256:" + "a" * 64


class RecordingLexical:
    def __init__(self) -> None:
        self._fingerprint = "bm25-fingerprint"
        self.queries: list[str] = []

    def search_identity_hits(
        self,
        query: str,
        levels,
        doc_ids=None,
        max_per_document=None,
    ):
        self.queries.append(query)
        return {
            "node": [
                {
                    "doc_id": "doc_a",
                    "document_revision": REVISION,
                    "node_id": node_id,
                    "match_level": "node",
                    "rank": rank,
                }
                for rank, node_id in enumerate(("n1", "n2", "n4"), 1)
            ]
        }


class RecordingDense:
    def __init__(self) -> None:
        self.ready = True
        self.runtime_device = "cpu"
        self.manifest = {"fingerprint": "dense-fingerprint"}
        self.rows = {
            "node": [{"node_id": f"row_{index}"} for index in range(10)],
        }
        self.queries: list[str] = []

    def search_text(self, query: str, levels, top_k: int, doc_ids=None):
        self.queries.append(query)
        return {
            "node": [
                {
                    "doc_id": "doc_a",
                    "document_revision": REVISION,
                    "node_id": node_id,
                    "match_level": "node",
                }
                for node_id in ("n2", "n3")
            ]
        }


class RecordingReranker:
    def model_fingerprint(self) -> dict[str, Any]:
        return {"model": "test-reranker"}

    def score(self, query: str, passages) -> list[float]:
        return [1.0 for _ in passages]

    def resource_metrics(self) -> dict[str, Any]:
        return {}

    def close(self) -> dict[str, Any]:
        return {}


class RecordingRegistry:
    def fingerprint(self) -> str:
        return "passage-registry"


def _node_hits(node_ids: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "doc_id": "doc_a",
            "document_revision": REVISION,
            "node_id": node_id,
            "match_level": "node",
            "rank": index,
            "retrieval_rank": index,
            "reranker_score": 0.5,
        }
        for index, node_id in enumerate(node_ids, 1)
    ]


def test_runtime_uses_single_query_when_bm25_query_is_omitted():
    lexical = RecordingLexical()
    dense = RecordingDense()
    runtime = CandidateSearchRuntime(lexical, dense)

    runtime.search("single query", mode="fusion", rerank=False)

    assert lexical.queries == ["single query"]
    assert dense.queries == ["single query"]


def test_runtime_routes_distinct_queries_to_channels_and_reranker(monkeypatch):
    lexical = RecordingLexical()
    dense = RecordingDense()
    reranker_queries: list[str] = []

    def fake_rerank(query, node_hits, registry, reranker):
        reranker_queries.append(query)
        return [dict(item) for item in node_hits]

    monkeypatch.setattr(
        "index_tree.infrastructure.search.candidate_pool.rerank_node_hits",
        fake_rerank,
    )
    runtime = CandidateSearchRuntime(
        lexical,
        dense,
        reranker=RecordingReranker(),
        rerank_registry=RecordingRegistry(),
    )

    result = runtime.search(
        "semantic query",
        bm25_query="bm25 query",
        mode="fusion",
        rerank=True,
    )

    assert lexical.queries == ["bm25 query"]
    assert dense.queries == ["semantic query"]
    assert reranker_queries == ["semantic query"]
    assert result["mode_used"] == "fusion"
    assert set(result["diagnostics"]["channels"]) == {"bm25", "semantic"}


def test_runtime_fusion_order_matches_rrf_for_unique_and_overlap_candidates():
    lexical = RecordingLexical()
    dense = RecordingDense()
    runtime = CandidateSearchRuntime(lexical, dense, rrf_k=60)

    result = runtime.search(
        "semantic query",
        bm25_query="bm25 query",
        levels=["node"],
        mode="fusion",
        rerank=False,
        top_k=10,
    )

    assert [hit["node_id"] for hit in result["node_hits"]] == [
        "n2",
        "n1",
        "n3",
        "n4",
    ]


def test_runtime_propagates_bm25_and_semantic_failures():
    class FailingLexical(RecordingLexical):
        def search_identity_hits(self, query, levels, doc_ids=None, max_per_document=None):
            raise SearchUnavailableError("bm25 down")

    runtime = CandidateSearchRuntime(
        FailingLexical(),
        RecordingDense(),
    )
    with pytest.raises(CandidateSearchError, match="bm25"):
        runtime.search("q", bm25_query="bm25 q", mode="fusion", rerank=False)

    class FailingDense(RecordingDense):
        def search_text(self, query, levels, top_k, doc_ids=None):
            raise DenseIndexError("dense down")

    runtime = CandidateSearchRuntime(RecordingLexical(), FailingDense())
    with pytest.raises(CandidateSearchError) as error:
        runtime.search("q", bm25_query="bm25 q", mode="fusion", rerank=False)
    assert error.value.code == "semantic_unavailable"


class RecordingBackend:
    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload or {
            "mode_used": "fusion",
            "document_hits": _node_hits([]),
            "node_hits": _node_hits(["n1", "n2"]),
            "warnings": [],
            "diagnostics": {
                "channels": ["bm25", "semantic"],
                "reranker": {"used": True},
            },
        }
        self.calls: list[dict[str, Any]] = []

    def search(
        self,
        query: str,
        bm25_query: str | None = None,
        levels=None,
        doc_ids=None,
        top_k: int = 20,
        max_per_document=None,
        mode: str = "auto",
        rerank: bool = False,
        bm25_union_top_k: int = 0,
    ):
        self.calls.append(
            {
                "query": query,
                "bm25_query": bm25_query,
                "levels": list(levels or ()),
                "doc_ids": doc_ids,
                "mode": mode,
                "rerank": rerank,
                "bm25_union_top_k": bm25_union_top_k,
            }
        )
        return self.payload


def test_service_always_requests_fixed_fusion_and_rerank():
    backend = RecordingBackend()
    service = RetrievalService(backend)

    result = service.search(
        SearchRequest(
            bm25_query="bm25 query",
            semantic_query="semantic query",
            levels=["document", "section", "node"],
            doc_ids=("doc_a",),
        )
    )

    assert backend.calls[0] == {
        "query": "semantic query",
        "bm25_query": "bm25 query",
        "levels": ["document", "section", "node"],
        "doc_ids": ["doc_a"],
        "mode": "fusion",
        "rerank": True,
        "bm25_union_top_k": 0,
    }
    assert result.mode_used == "fusion_rerank"
    assert result.diagnostics["channels"] == ("bm25", "semantic")


def test_service_rejects_non_fusion_or_degraded_paths():
    backend = RecordingBackend(
        payload={
            "mode_used": "bm25",
            "document_hits": [],
            "node_hits": [],
            "warnings": [],
            "diagnostics": {"channels": ["bm25"], "reranker": {"used": True}},
        }
    )
    service = RetrievalService(backend)
    with pytest.raises(Exception, match="fixed fusion"):
        service.search(SearchRequest(bm25_query="b", semantic_query="s"))

    backend = RecordingBackend(
        payload={
            "mode_used": "fusion",
            "document_hits": [],
            "node_hits": _node_hits(["n1"]),
            "warnings": [{"code": "reranker_failed", "message": "rerank failed"}],
            "diagnostics": {
                "channels": ["bm25", "semantic"],
                "reranker": {"used": False},
            },
        }
    )
    service = RetrievalService(backend)
    with pytest.raises(Exception, match="degrade"):
        service.search(SearchRequest(bm25_query="b", semantic_query="s"))


def test_service_accepts_empty_fusion_result():
    backend = RecordingBackend(
        payload={
            "mode_used": "fusion",
            "document_hits": [],
            "node_hits": [],
            "warnings": [],
            "diagnostics": {
                "channels": ["bm25", "semantic"],
                "reranker": {"used": False},
            },
        }
    )
    service = RetrievalService(backend)

    result = service.search(SearchRequest(bm25_query="b", semantic_query="s"))

    assert result.mode_used == "fusion_rerank"
    assert result.document_hits == ()
    assert result.node_hits == ()


class _AppRuntime:
    def __init__(self, service: RetrievalService, workspace: Path) -> None:
        self.environment = {"PAGEINDEX_WORKSPACE": str(workspace)}
        self.retrieval = service

    def preflight(self) -> dict[str, Any]:
        return {}


def test_http_contract_trims_queries_and_rejects_legacy_fields(tmp_path):
    backend = RecordingBackend()
    runtime = _AppRuntime(RetrievalService(backend), tmp_path)

    with TestClient(create_app(runtime)) as http:
        response = http.post(
            "/agent/search",
            json={
                "bm25_query": "  bm25 query  ",
                "semantic_query": "  semantic query  ",
                "levels": ["document", "section", "node"],
                "doc_ids": ["doc_a"],
            },
        )
        assert response.status_code == 200
        assert response.json()["mode_used"] == "fusion_rerank"
        assert backend.calls[0]["bm25_query"] == "bm25 query"
        assert backend.calls[0]["query"] == "semantic query"

        legacy = http.post(
            "/agent/search",
            json={
                "query": "old",
                "bm25_query": "b",
                "semantic_query": "s",
            },
        )
        assert legacy.status_code == 422

        legacy_mode = http.post(
            "/agent/search",
            json={
                "bm25_query": "b",
                "semantic_query": "s",
                "mode": "auto",
            },
        )
        assert legacy_mode.status_code == 422

        legacy_degraded = http.post(
            "/agent/search",
            json={
                "bm25_query": "b",
                "semantic_query": "s",
                "allow_degraded": True,
            },
        )
        assert legacy_degraded.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"bm25_query": "b"},
        {"semantic_query": "s"},
        {"bm25_query": "   ", "semantic_query": "s"},
        {"bm25_query": "b", "semantic_query": "   "},
        {"bm25_query": "b" * 1001, "semantic_query": "s"},
        {"bm25_query": 42, "semantic_query": "s"},
        {"bm25_query": None, "semantic_query": "s"},
    ],
)
def test_http_rejects_invalid_dual_queries(tmp_path, payload):
    runtime = _AppRuntime(
        RetrievalService(RecordingBackend()),
        tmp_path,
    )

    with TestClient(create_app(runtime)) as http:
        response = http.post("/agent/search", json=payload)

    assert response.status_code == 422


def _write_search_trace(path, *, bm25="RAVEN-731", semantic="Who approves?"):
    import sqlite3

    connection = sqlite3.connect(str(path))
    connection.executescript(
        """
        CREATE TABLE events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            turn_id TEXT,
            occurred_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            method TEXT,
            path TEXT,
            status_code INTEGER,
            duration_ms REAL,
            error_code TEXT,
            error_type TEXT,
            payload_json TEXT NOT NULL
        );
        """
    )
    started = {
        "request": {
            "content_type": "application/json",
            "body": {
                "bm25_query": bm25,
                "semantic_query": semantic,
                "levels": ["document", "section", "node"],
                "doc_ids": ["doc_1"],
            },
        }
    }
    completed = {
        "response": {
            "content_type": "application/json",
            "body": {
                "mode_used": "fusion_rerank",
                "warnings": [],
                "diagnostics": {
                    "channels": ["bm25", "semantic"],
                    "reranker": {"used": True},
                },
            },
        }
    }
    connection.execute(
        """
        INSERT INTO events (
            session_id, request_id, turn_id, occurred_at, event_type,
            method, path, status_code, payload_json
        ) VALUES (?, ?, ?, ?, 'request.started', 'POST', '/agent/search', NULL, ?)
        """,
        ("sess_1", "req_1", "turn_1", "2026-08-09T00:00:00Z", json.dumps(started)),
    )
    connection.execute(
        """
        INSERT INTO events (
            session_id, request_id, turn_id, occurred_at, event_type,
            method, path, status_code, payload_json
        ) VALUES (?, ?, ?, ?, 'request.completed', 'POST', '/agent/search', 200, ?)
        """,
        (
            "sess_1",
            "req_1",
            "turn_1",
            "2026-08-09T00:00:01Z",
            json.dumps(completed),
        ),
    )
    connection.commit()
    connection.close()


def test_live_trace_audit_accepts_dual_query_fusion(tmp_path):
    database = tmp_path / "sessions.sqlite3"
    _write_search_trace(database)

    audit = _audit_backend_search(database)
    ok, message = _check_audit(audit)

    assert ok is True
    assert message == "backend trace matches the dual-query fixed-fusion contract"
    assert audit["request"]["keys"] == [
        "bm25_query",
        "doc_ids",
        "levels",
        "semantic_query",
    ]


def test_live_trace_audit_rejects_identical_queries(tmp_path):
    database = tmp_path / "sessions.sqlite3"
    _write_search_trace(database, bm25="same", semantic="same")

    audit = _audit_backend_search(database)
    ok, message = _check_audit(audit)

    assert ok is False
    assert "identical" in message

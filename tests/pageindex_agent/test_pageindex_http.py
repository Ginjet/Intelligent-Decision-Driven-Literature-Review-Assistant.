from __future__ import annotations

import json

import httpx
import pytest

from pageindex_agent.infrastructure.pageindex_http import (
    PageIndexHTTPClient,
    PageIndexHTTPError,
    bind_backend_trace,
)

from conftest import REVISION


def test_search_injects_frozen_scope_and_parses_batch():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/agent/search":
            return httpx.Response(200, json={"node_hits": [], "document_hits": [], "warnings": [], "visible_top_k": 0})
        return httpx.Response(200, json={"documents": [{"doc_id": "doc_1", "document_revision": REVISION}]})

    client = PageIndexHTTPClient("http://test", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"))
    view = client.research_view()
    view.search("q", "semantic q", ["doc_1"])
    refs = view._client.list_document_refs()
    assert requests[0].url.path == "/agent/search"
    assert requests[0].content and b'"doc_ids":["doc_1"]' in requests[0].content
    assert refs == [{"doc_id": "doc_1", "document_revision": REVISION}]


def test_search_body_contains_exact_effective_subset():
    observed = []

    def handler(request):
        observed.append(json.loads(request.content))
        return httpx.Response(200, json={"node_hits": [], "document_hits": [], "warnings": [], "visible_top_k": 0})

    client = PageIndexHTTPClient("http://test", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"))
    client.research_view().search("q", "semantic q", ["doc_2", "doc_1"])

    assert observed[0]["doc_ids"] == ["doc_2", "doc_1"]
    assert observed[0]["bm25_query"] == "q"
    assert observed[0]["semantic_query"] == "semantic q"
    assert observed[0]["levels"] == ["document", "section", "node"]
    assert "query" not in observed[0]
    assert "mode" not in observed[0]
    assert "bm25_union_top_k" not in observed[0]
    assert "allow_degraded" not in observed[0]


def test_stale_top_level_error_is_not_retried():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(409, json={"error": {"code": "stale_revision", "message": "stale", "details": {}}})

    client = PageIndexHTTPClient("http://test", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"))
    with pytest.raises(PageIndexHTTPError, match="stale"):
        client.research_view().evidence_refs([{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION}])
    assert calls == 1


def test_research_http_client_propagates_backend_trace():
    observed = []

    def handler(request):
        observed.append(dict(request.headers))
        return httpx.Response(200, json={"documents": [{"doc_id": "doc_1", "document_revision": REVISION}]})

    client = PageIndexHTTPClient("http://test", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"))
    with bind_backend_trace("conv_1", "turn_1"):
        client.list_document_refs()

    assert observed[0]["x-pageindex-session-id"] == "conv_1"
    assert observed[0]["x-pageindex-turn-id"] == "turn_1"


def test_document_source_reads_revision_bound_pdf_bytes():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"%PDF-1.7\nfixture")

    client = PageIndexHTTPClient(
        "http://test",
        client=httpx.Client(
            transport=httpx.MockTransport(handler),
            base_url="http://test",
        ),
    )

    source = client.research_view().document_source(
        {"doc_id": "doc_1", "document_revision": REVISION}
    )

    assert source.startswith(b"%PDF-1.7")
    assert requests[0].url.path == "/agent/documents/doc_1/source"
    assert requests[0].url.params["document_revision"] == REVISION


def test_batch_adapter_preserves_input_index_and_public_retryable_error():
    def handler(request):
        assert request.url.path == "/agent/nodes/descriptors"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"input_index": 1, "value": {"doc_id": "doc_1", "node_id": "0002", "document_revision": REVISION, "summary": "second"}},
                    {"input_index": 0, "error": {"code": "temporary_node_failure", "message": "try again", "retryable": True, "details": {"source": "test"}}},
                ]
            },
        )

    client = PageIndexHTTPClient("http://test", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"))
    result = client.research_view().node_descriptors(
        [
            {"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION},
            {"doc_id": "doc_1", "node_id": "0002", "document_revision": REVISION},
        ]
    )

    assert result[0]["input_index"] == 0
    assert result[0]["error"]["code"] == "temporary_node_failure"
    assert result[0]["error"]["retryable"] is True
    assert result[1]["value"]["node_id"] == "0002"


def test_search_body_is_strict_dual_query_and_never_sends_policy_fields():
    observed = []

    def handler(request):
        observed.append(json.loads(request.content))
        return httpx.Response(200, json={"node_hits": [], "document_hits": [], "warnings": [], "visible_top_k": 0})

    client = PageIndexHTTPClient(
        "http://test",
        client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test"),
    )
    client.research_view().search("q", "semantic q", ["doc_1"])

    assert set(observed[0]) == {
        "bm25_query",
        "semantic_query",
        "levels",
        "doc_ids",
    }
    assert "allow_degraded" not in observed[0]

from __future__ import annotations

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
    view.search("q", ["doc_1"])
    refs = view._client.list_document_refs()
    assert requests[0].url.path == "/agent/search"
    assert requests[0].content and b'"doc_ids":["doc_1"]' in requests[0].content
    assert refs == [{"doc_id": "doc_1", "document_revision": REVISION}]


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

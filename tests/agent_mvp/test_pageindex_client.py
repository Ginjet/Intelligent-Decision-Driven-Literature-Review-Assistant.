import pytest

from examples.react_agent.pageindex_client import PageIndexClient, PageIndexHttpError


def test_search_posts_public_payload(fake_json_transport, trace_recorder) -> None:
    fake_json_transport.queue(
        200,
        {
            "node_hits": [],
            "document_hits": [],
            "candidate_pool_size": 0,
            "visible_top_k": 10,
            "mode_used": "semantic_rerank",
            "warnings": [],
            "diagnostics": {},
        },
    )
    client = PageIndexClient(
        "http://pageindex.test", 30, fake_json_transport, trace_recorder
    )

    payload = client.search({"query": "rollback", "mode": "auto"}, step=1)

    assert payload["mode_used"] == "semantic_rerank"
    assert fake_json_transport.requests[0].method == "POST"
    assert fake_json_transport.requests[0].path == "/agent/search"


def test_public_error_becomes_pageindex_http_error(
    fake_json_transport, trace_recorder
) -> None:
    fake_json_transport.queue(
        404,
        {
            "error": {
                "code": "unknown_node",
                "message": "missing",
                "details": {},
            }
        },
    )
    client = PageIndexClient(
        "http://pageindex.test", 30, fake_json_transport, trace_recorder
    )

    with pytest.raises(PageIndexHttpError) as caught:
        client.node_guide(
            {
                "node_ref": {
                    "doc_id": "d",
                    "node_id": "n",
                    "document_revision": "sha256:" + "a" * 64,
                }
            },
            step=2,
        )

    assert caught.value.code == "unknown_node"
    assert caught.value.status == 404

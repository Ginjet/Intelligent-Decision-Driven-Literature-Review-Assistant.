from __future__ import annotations

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.checkpoint import (
    RecoveryContext,
    restore_context,
    snapshot_context,
)
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1", "doc_2"],
        documents=[
            DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="one.md"),
            DocumentSummary(doc_id="doc_2", document_revision=REVISION, document_type="md", doc_name="two.md"),
        ],
    )


class MixedResearch(FakeResearch):
    def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
        self.search_scopes.append(list(doc_ids))
        return {
            "mode_used": "fusion_rerank",
            "visible_top_k": 1,
            "document_hits": [
                {"doc_id": "doc_1", "document_revision": REVISION, "match_level": "document", "rank": 1},
                {"doc_id": "doc_2", "document_revision": REVISION, "match_level": "document", "rank": 2},
            ],
            "node_hits": [
                {"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "match_level": "section", "rank": 1},
                {"doc_id": "doc_2", "node_id": "0002", "document_revision": REVISION, "match_level": "section", "rank": 2},
                {"doc_id": "doc_2", "node_id": "0003", "document_revision": REVISION, "match_level": "node", "rank": 3},
            ],
            "warnings": [],
            "diagnostics": {"reranker": {"used": True}},
        }


def test_new_checkpoint_round_trips_effective_subset_document_matches_and_node_cursor():
    request = _request()
    context = ResearchContext.create(request)
    tools = ResearchTools(MixedResearch(), context, formal=True)
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "q"}], "updates": []})
    first = tools.execute("search", {"call_id": "call_1", "objective": "find", "bm25_query": "q", "semantic_query": "q", "doc_ids": ["doc_2", "doc_1"], "evidence_task_ids": ["et_001"]})
    snapshot = snapshot_context(context, {"attempt_id": "attempt_1"})
    restored = restore_context(request, snapshot, RecoveryContext(reason="initial", target_attempt_id="attempt_2"))

    result_set = restored.result_sets[first["result_set_id"]]
    assert result_set.bm25_query == "q"
    assert result_set.semantic_query == "q"
    assert result_set.effective_document_ids == ("doc_1", "doc_2")
    assert result_set.document_match_count == 2
    assert result_set.document_matches[0]["doc_id"] == "doc_1"
    assert "document_revision" not in result_set.document_matches[0]
    assert result_set.exposed_node_count == 1
    active_continuations = [record.continuation_id for record in restored.continuations.active()]
    assert len(active_continuations) == 1

    second = tools.execute("continue_result", {"objective": "more", "continuation_id": first["continuation"]["continuation_id"], "evidence_task_ids": ["et_001"]})
    assert [item["ref"]["node_id"] for item in second["handles"]] == ["0002"]


def test_v3_checkpoint_is_rejected_without_single_query_migration():
    request = _request()
    base = ResearchContext.create(request)
    snapshot = snapshot_context(base, {"attempt_id": "attempt_1"})
    state = snapshot.model_dump(mode="json")
    state["state"]["result_sets"] = [
        {
            "search_result_set_id": "srs_0001",
            "source_call_id": "call_1",
            "query": "q",
            "objective": "find",
            "scope_fingerprint": base.scope_fingerprint,
            "mode_used": "auto",
            "warnings": [],
            "diagnostics": {},
            "document_matches": [],
            "ordered_node_hits": [],
            "visible_page_size": 0,
            "exposed_node_count": 0,
        }
    ]
    state["schema_version"] = 3
    legacy = type(snapshot).model_validate(state)

    with pytest.raises(ValueError, match="unsupported research checkpoint schema"):
        restore_context(
            request,
            legacy,
            RecoveryContext(reason="initial", target_attempt_id="attempt_2"),
        )


def test_v4_result_set_with_missing_query_is_rejected():
    request = _request()
    base = ResearchContext.create(request)
    snapshot = snapshot_context(base, {"attempt_id": "attempt_1"})
    state = snapshot.model_dump(mode="json")
    state["state"]["result_sets"] = [
        {
            "search_result_set_id": "srs_0001",
            "source_call_id": "call_1",
            "bm25_query": "q",
            "objective": "find",
            "scope_fingerprint": base.scope_fingerprint,
            "mode_used": "auto",
            "warnings": [],
            "diagnostics": {},
            "document_matches": [],
            "ordered_node_hits": [],
            "visible_page_size": 0,
            "exposed_node_count": 0,
        }
    ]
    state["schema_version"] = 4
    invalid = type(snapshot).model_validate(state)

    with pytest.raises(ValueError, match="both queries"):
        restore_context(
            request,
            invalid,
            RecoveryContext(reason="initial", target_attempt_id="attempt_2"),
        )

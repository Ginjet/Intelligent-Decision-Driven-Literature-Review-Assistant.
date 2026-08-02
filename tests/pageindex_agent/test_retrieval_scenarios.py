from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="md",
                doc_name="notes.md",
                line_count=12,
            )
        ],
    )


def test_search_exposes_visible_candidate_prefix_and_remaining_cursor() -> None:
    class RankedResearch(FakeResearch):
        def search(self, query, doc_ids, *, levels=None, top_k=20):
            payload = super().search(query, doc_ids, levels=levels, top_k=top_k)
            payload["node_hits"] = [
                {
                    "doc_id": "doc_1",
                    "node_id": f"node_{index}",
                    "document_revision": REVISION,
                    "match_level": "node",
                    "rank": index,
                }
                for index in range(1, 5)
            ]
            payload["visible_top_k"] = 2
            return payload

    context = ResearchContext.create(_request())
    tools = ResearchTools(RankedResearch(), context)

    result = tools.execute("search_documents", {"query": "deadline"})
    context_payload = context.model_context({"required_aspects": ["deadline"]})

    assert result["candidate_ids"] == ["cand_001", "cand_002"]
    assert result["remaining"] == 2
    assert context_payload["candidate_pool"]["cursor"] == 2
    assert [item["candidate_id"] for item in context_payload["candidates"]] == [
        "cand_001",
        "cand_002",
    ]

    expanded = tools.execute("inspect_more_candidates", {"count": 1})
    assert [item["candidate_id"] for item in expanded["candidates"]] == [
        "cand_003"
    ]
    assert expanded["remaining"] == 1


def test_context_contains_scope_refs_and_evidence_locator_without_private_paths() -> None:
    context = ResearchContext.create(_request())
    observation = context.observations.add(
        source_kind="markdown_lines",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 2,
            "end_line": 4,
            "private_path": "C:/secret/document.md",
        },
        text="The deadline is 30 June.",
        document_name="notes.md",
    )
    projected = context.model_context({"required_aspects": ["deadline"]})

    assert projected["scope"]["document_refs"] == [
        {"doc_id": "doc_1", "document_revision": REVISION}
    ]
    assert projected["observations"][0]["observation_id"] == observation.observation_id
    assert "private_path" not in projected["observations"][0]["source_ref"]

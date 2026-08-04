from __future__ import annotations

import json

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.state import ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request(*, document_type: str = "md", page_count: int | None = None) -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type=document_type, doc_name="notes.md", line_count=12, page_count=page_count)],
    )


def test_search_returns_uniform_navigation_envelope_and_no_long_term_candidate_pool():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context)

    result = tools.execute("search", {"objective": "find the deadline", "query": "deadline"})
    projected = context.model_context()

    assert result["status"] == "progress"
    assert set(result) == {"objective", "status", "handles", "observations", "navigation", "warnings", "error"}
    assert result["observations"] == []
    assert result["handles"][0]["handle"] == "h_001"
    assert "candidate_pool" not in projected["research_state"]
    assert "candidates" not in projected["research_state"]
    assert "document_revision" not in json.dumps(projected)


def test_objective_is_required_and_query_is_only_search_input():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context)
    with pytest.raises(ResearchContractError, match="objective"):
        tools.execute("search", {"query": "deadline"})
    schemas = {item["name"]: item for item in tools.schemas()}
    assert "query" in schemas["search"]["parameters"]["properties"]
    assert all("query" not in item["parameters"]["properties"] for name, item in schemas.items() if name != "search")


def test_candidate_handle_is_consumed_after_read_and_unknown_handle_is_blocked():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context)
    tools.execute("search", {"objective": "find deadline", "query": "deadline"})
    result = tools.execute("read_text", {"objective": "confirm deadline", "handles": ["h_001"]})
    assert result["status"] == "progress"
    assert result["observations"][0]["observation_id"] == "obs_001"
    assert not context.handles.has("h_001")
    repeated = tools.execute("read_text", {"objective": "read the expired handle", "handles": ["h_001"]})
    assert repeated["status"] == "blocked"
    assert repeated["error"]["code"] == "handle_expired"


def test_duplicate_action_is_blocked_with_same_objective_and_identity():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context)
    first = tools.execute("search", {"objective": "find deadline", "query": "deadline"})
    repeated = tools.execute("search", {"objective": "find deadline", "query": "deadline"})
    assert first["status"] == "progress"
    assert repeated["status"] == "blocked"
    assert repeated["error"]["code"] == "duplicate_tool_call"


def test_direct_line_coordinate_reads_without_search():
    research = FakeResearch()
    context = ResearchContext.create(_request())
    tools = ResearchTools(research, context)
    result = tools.execute(
        "read_text",
        {"objective": "confirm the deadline", "doc_id": "doc_1", "start_line": 2, "end_line": 4},
    )
    assert result["status"] == "progress"
    assert research.calls == ["evidence_lines"]

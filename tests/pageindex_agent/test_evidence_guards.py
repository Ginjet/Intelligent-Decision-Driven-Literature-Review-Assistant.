from __future__ import annotations

import pytest

from pageindex_agent.research.state import CitationRegistry, ObservationRegistry, RefRegistry, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def test_scope_and_revision_are_pinned():
    registry = RefRegistry(["doc_1"])
    registry.accept({"doc_id": "doc_1", "document_revision": REVISION, "node_id": "0001"})
    with pytest.raises(ResearchContractError, match="outside"):
        registry.accept({"doc_id": "doc_2", "document_revision": REVISION, "node_id": "0001"})
    with pytest.raises(ResearchContractError, match="changed"):
        registry.accept({"doc_id": "doc_1", "document_revision": "sha256:" + "b" * 64, "node_id": "0001"})


def test_only_registered_observations_can_be_cited():
    observations = ObservationRegistry()
    registry = CitationRegistry(observations)
    with pytest.raises(ResearchContractError, match="unavailable"):
        registry.citations_for(["obs_001"])
    observation = observations.add(source_kind="markdown_lines", source_ref={"doc_id": "doc_1", "document_revision": REVISION, "start_line": 1, "end_line": 2}, text="evidence", document_name="notes.md")
    assert registry.citations_for([observation.observation_id])[0].source_kind == "markdown_lines"


def test_navigation_candidates_and_visual_tools_do_not_become_evidence():
    from pageindex_agent.domain import DocumentSummary, TurnRequest

    request = TurnRequest(turn_id="turn_1", conversation_id="conv_1", question="q", scope_doc_ids=["doc_1"], documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=1)])
    from pageindex_agent.research.state import ResearchContext

    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=False)
    names = {item["name"] for item in tools.schemas()}
    assert "view_pages" not in names
    with pytest.raises(ResearchContractError, match="cannot use visual"):
        tools.execute("view_pages", {"page_ids": ["page_001"]})


def test_responses_tool_schemas_require_all_declared_parameters():
    tools = ResearchTools(FakeResearch(), None, vision=True)

    for tool in tools.schemas():
        parameters = tool["parameters"]
        assert set(parameters["required"]) == set(parameters["properties"])

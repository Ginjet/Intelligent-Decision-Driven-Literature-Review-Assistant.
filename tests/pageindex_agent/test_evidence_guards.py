from __future__ import annotations

import pytest

from pageindex_agent.research.state import (
    CitationRegistry,
    ObservationRegistry,
    RefRegistry,
    ResearchContractError,
    normalize_answer_evidence,
)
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


def test_same_source_identity_is_deduplicated_across_observations():
    observations = ObservationRegistry()
    registry = CitationRegistry(observations)
    source = {
        "doc_id": "doc_1",
        "document_revision": REVISION,
        "physical_page": 2,
    }
    first = observations.add(
        source_kind="rendered_page",
        source_ref=source,
        text="first render",
        document_name="report.pdf",
    )
    second = observations.add(
        source_kind="rendered_page",
        source_ref=source,
        text="second render",
        document_name="report.pdf",
    )

    citations = registry.citations_for([first.observation_id, second.observation_id])

    assert first.observation_id == second.observation_id
    assert len(observations.items) == 1
    assert len(citations) == 1
    assert citations[0].citation_id == "cite_001"


def test_provider_citations_merge_valid_observations_and_drop_unknown_ids():
    observations = ObservationRegistry()
    first = observations.add(
        source_kind="rendered_page",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "physical_page": 2,
        },
        text="first render",
        document_name="report.pdf",
    )
    second = observations.add(
        source_kind="pdf_page",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "physical_page": 3,
        },
        text="second page",
        document_name="report.pdf",
    )

    clean_text, evidence_ids = normalize_answer_evidence(
        "A related detail.\ue000cite\ue002"
        f"{first.observation_id}\ue002{second.observation_id}"
        "\ue002obs_999\ue001",
        [],
        observations,
    )

    assert clean_text == "A related detail."
    assert evidence_ids == [first.observation_id, second.observation_id]


def test_navigation_candidates_and_visual_tools_do_not_become_evidence():
    from pageindex_agent.domain import DocumentSummary, TurnRequest

    request = TurnRequest(turn_id="turn_1", conversation_id="conv_1", question="q", scope_doc_ids=["doc_1"], documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=1)])
    from pageindex_agent.research.state import ResearchContext

    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=False)
    names = {item["name"] for item in tools.schemas()}
    assert not names.intersection(
        {"explore_page_window", "view_pages", "view_assets"}
    )
    with pytest.raises(ResearchContractError) as error:
        tools.execute("view_pages", {"page_ids": ["page_001"]})
    assert error.value.code == "visual_capability_disabled"


def test_visual_tools_are_hidden_and_rejected_before_pageindex_calls():
    from pageindex_agent.domain import DocumentSummary, TurnRequest
    from pageindex_agent.research.state import ResearchContext

    class RecordingResearch(FakeResearch):
        def __init__(self):
            super().__init__()
            self.calls: list[str] = []

        def evidence_refs(self, node_refs):
            self.calls.append("evidence_refs")
            return super().evidence_refs(node_refs)

        def rendered_pages(self, refs):
            self.calls.append("rendered_pages")
            return super().rendered_pages(refs)

        def extracted_assets(self, refs):
            self.calls.append("extracted_assets")
            return super().extracted_assets(refs)

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="pdf",
                doc_name="report.pdf",
                page_count=1,
            )
        ],
    )
    context = ResearchContext.create(request)
    research = RecordingResearch()
    tools = ResearchTools(research, context, vision=False)

    for name in ("explore_page_window", "view_pages", "view_assets"):
        with pytest.raises(ResearchContractError) as error:
            tools.execute(name, {})
        assert error.value.code == "visual_capability_disabled"

    assert research.calls == []
    assert context.page_refs == {}
    assert context.asset_refs == {}
    assert context.observations.items == {}


def test_vision_enabled_schemas_keep_all_visual_tools():
    tools = ResearchTools(FakeResearch(), None, vision=True)

    names = {item["name"] for item in tools.schemas()}

    assert names.issuperset(
        {"explore_page_window", "view_pages", "view_assets"}
    )


def test_responses_tool_schemas_require_all_declared_parameters():
    tools = ResearchTools(FakeResearch(), None, vision=True)

    for tool in tools.schemas():
        parameters = tool["parameters"]
        assert set(parameters["required"]) == set(parameters["properties"])

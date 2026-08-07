from __future__ import annotations

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.contracts import AnswerBlock
from pageindex_agent.research.state import BudgetState, CitationRegistry, HandleRegistry, ObservationRegistry, RefRegistry, ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=2)],
    )


def test_scope_and_revision_are_pinned():
    registry = RefRegistry(["doc_1"])
    registry.accept({"doc_id": "doc_1", "document_revision": REVISION, "node_id": "0001"})
    with pytest.raises(ResearchContractError, match="scope"):
        registry.accept({"doc_id": "doc_2", "document_revision": REVISION, "node_id": "0001"})
    with pytest.raises(ResearchContractError, match="changed"):
        registry.accept({"doc_id": "doc_1", "document_revision": "sha256:" + "b" * 64, "node_id": "0001"})


def test_only_registered_observations_can_be_cited():
    observations = ObservationRegistry()
    registry = CitationRegistry(observations)
    with pytest.raises(ResearchContractError, match="unavailable"):
        registry.citations_for(["obs_001"])
    observation = observations.add(
        source_kind="markdown_lines",
        source_ref={"doc_id": "doc_1", "document_revision": REVISION, "start_line": 1, "end_line": 2},
        text="evidence",
        document_name="notes.md",
    )
    assert registry.citations_for([observation.observation_id])[0].source_kind == "markdown_lines"


def test_observation_registry_reports_reused_source_without_new_observation():
    observations = ObservationRegistry()
    kwargs = {
        "source_kind": "markdown_lines",
        "source_ref": {"doc_id": "doc_1", "document_revision": REVISION, "start_line": 1, "end_line": 2},
        "text": "evidence",
        "document_name": "notes.md",
    }
    first, created = observations.add(**kwargs)
    second, reused = observations.add(**kwargs)
    assert created is True
    assert reused is False
    assert first.observation_id == second.observation_id


def test_handle_registry_reclaims_inactive_capacity_and_keeps_monotonic_ids():
    refs = RefRegistry(["doc_1"])
    registry = HandleRegistry(refs, max_handles=1)
    first = registry.create(kind="candidate", ref={"doc_id": "doc_1", "document_revision": REVISION, "node_id": "0001"}, objective="q", created_action=1, remaining_uses=1)
    registry.commit(first.handle_id, operation="inspect")
    second = registry.create(kind="candidate", ref={"doc_id": "doc_1", "document_revision": REVISION, "node_id": "0002"}, objective="q", created_action=2, remaining_uses=1)
    assert first.handle_id == "h_001"
    assert second.handle_id == "h_002"


def test_budget_uses_effect_delta_instead_of_progress_status_string():
    budget = BudgetState(max_tool_calls=5, max_vision_calls=1, max_no_progress=3)
    budget.record("progress", {"kind": "none", "new_navigation": 0, "new_actionable_handles": 0, "new_observations": 0})
    assert budget.no_progress_streak == 1
    budget.record("progress", {"kind": "evidence", "new_navigation": 0, "new_actionable_handles": 0, "new_observations": 1})
    assert budget.no_progress_streak == 0


def test_answer_blocks_separate_history_recall_from_current_evidence():
    evidence = AnswerBlock(text="current", source="current_evidence", evidence_ids=["obs_001"])
    history = AnswerBlock(text="previous", source="history_recall", history_message_ids=["msg_001"])
    assert evidence.history_message_ids == []
    assert history.evidence_ids == []
    with pytest.raises(ValueError):
        AnswerBlock(text="bad", source="current_evidence", evidence_ids=["obs_001"], history_message_ids=["msg_001"])


def test_visual_tools_are_hidden_and_rejected_without_vision():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, vision=False)
    assert {item["name"] for item in tools.schemas()} == {"search", "inspect", "read_text", "locate_page", "manage_research_ledger"}
    result = tools.execute("view_page", {"objective": "inspect the figure"})
    assert result["status"] == "blocked"
    assert result["error"]["code"] == "visual_capability_disabled"


def test_vision_tools_are_available_only_after_capability_gate():
    request = _request().model_copy(
        update={
            "documents": [
                _request().documents[0].model_copy(
                    update={"document_type": "pdf", "page_count": 2}
                )
            ]
        }
    )
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=True)
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "inspect page"}], "updates": []})
    assert {"view_page", "view_asset"}.issubset({item["name"] for item in tools.schemas()})
    result = tools.execute("view_page", {"objective": "view page two", "physical_page": 2, "doc_id": "doc_1", "evidence_task_ids": ["et_001"]})
    assert result["status"] == "progress"
    assert result["observations"][0]["source_kind"] == "rendered_page"

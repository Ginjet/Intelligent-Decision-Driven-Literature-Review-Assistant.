from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.prompts import (
    FINALIZE_PROMPT,
    QUERY_PLANNER_PROMPT,
    RESEARCH_DECISION_PROMPT,
    decision_prompt,
    planning_prompt,
)
from pageindex_agent.research.state import ResearchContext


def test_public_prompt_contract_has_one_shared_research_path() -> None:
    assert "required aspects" in QUERY_PLANNER_PROMPT
    assert "visual intent" in QUERY_PLANNER_PROMPT
    assert "Navigation" in RESEARCH_DECISION_PROMPT
    assert "registered observations" in FINALIZE_PROMPT
    assert len(RESEARCH_DECISION_PROMPT) < 600


def test_prompts_project_capabilities_and_do_not_request_hidden_reasoning() -> None:
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is on page 2?",
        scope_doc_ids=["doc_1"],
    )

    plan = planning_prompt(request)
    decision = decision_prompt(
        request,
        {
            "plan": {"visual_intent": True},
            "capabilities": {"vision_enabled": False},
            "scope": {"document_refs": []},
            "candidate_pool": {"remaining": 0},
            "observations": [],
        },
        must_finalize=False,
    )

    assert "What is on page 2?" in plan
    assert "vision=false" in decision
    assert "visual_capability" not in decision
    assert "hidden reasoning" in RESEARCH_DECISION_PROMPT
    assert "Visual tools are unavailable" in decision


def test_planning_prompt_exposes_selected_documents_without_external_material_requests() -> None:
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What does this paper discuss?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision="sha256:" + "a" * 64,
                document_type="pdf",
                doc_name="ASIL.pdf",
                page_count=12,
            )
        ],
    )

    prompt = planning_prompt(request)
    context = ResearchContext.create(request).model_context()

    assert "ASIL.pdf" in prompt
    assert "already available through PageIndex" in prompt
    assert context["scope"]["documents"] == [
        {
            "doc_id": "doc_1",
            "doc_name": "ASIL.pdf",
            "document_type": "pdf",
            "page_count": 12,
            "line_count": None,
        }
    ]


def test_planning_prompt_stays_compact_for_provider_compatibility() -> None:
    assert len(QUERY_PLANNER_PROMPT) < 600
    assert "required aspects" in QUERY_PLANNER_PROMPT
    assert "visual intent" in QUERY_PLANNER_PROMPT


def test_finalization_prompt_forbids_navigation_citations() -> None:
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="question",
        scope_doc_ids=["doc_1"],
    )

    prompt = decision_prompt(
        request,
        {
            "plan": {"required_aspects": ["answer"]},
            "capabilities": {"vision_enabled": True},
            "observations": [],
        },
        must_finalize=True,
    )

    assert "Do not call tools" in FINALIZE_PROMPT
    assert "registered observations" in FINALIZE_PROMPT
    assert "must_finalize=true" in prompt

from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.prompts import (
    EVIDENCE_ASSESSMENT_PROMPT,
    FINALIZE_PROMPT,
    QUERY_PLANNER_PROMPT,
    RESEARCH_DECISION_PROMPT,
    decision_prompt,
    planning_prompt,
)
from pageindex_agent.research.state import ResearchContext


def test_public_prompt_contract_has_one_shared_research_path() -> None:
    assert "required_aspects" in QUERY_PLANNER_PROMPT
    assert "visual_intent" in QUERY_PLANNER_PROMPT
    assert "navigation" in RESEARCH_DECISION_PROMPT
    assert "observation IDs" in FINALIZE_PROMPT
    assert "covered" in EVIDENCE_ASSESSMENT_PROMPT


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

    assert "Do not search" in plan
    assert "vision=false" in decision
    assert "visual_capability" not in decision
    assert "hidden reasoning" in decision
    assert "visual tools are unavailable" in decision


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
    assert "Never ask the user for a document link" in prompt
    assert context["scope"]["documents"] == [
        {
            "doc_id": "doc_1",
            "doc_name": "ASIL.pdf",
            "document_type": "pdf",
            "page_count": 12,
            "line_count": None,
        }
    ]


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

    assert "Do not call tools" in prompt
    assert "search hits" in prompt
    assert "must_finalize=True" in prompt

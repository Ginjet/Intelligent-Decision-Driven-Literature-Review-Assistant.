from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.prompts import FINALIZE_PROMPT, RESEARCH_DECISION_PROMPT, decision_prompt
from pageindex_agent.research.state import ResearchContext


def test_prompt_has_one_autonomous_research_path():
    assert "exactly one action" in RESEARCH_DECISION_PROMPT
    assert "Navigation is not evidence" in RESEARCH_DECISION_PROMPT
    assert "Never invent a node ID" in RESEARCH_DECISION_PROMPT
    assert "exactly one locator form" in RESEARCH_DECISION_PROMPT
    assert "never repeat the same invalid call" in RESEARCH_DECISION_PROMPT
    assert "history_recall" in RESEARCH_DECISION_PROMPT
    assert "Do not call tools" in FINALIZE_PROMPT
    assert "QueryPlan" not in RESEARCH_DECISION_PROMPT
    assert "bootstrap" not in RESEARCH_DECISION_PROMPT


def test_prompt_projects_question_context_scope_state_capabilities_and_budget():
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is on page 2?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="pdf", doc_name="report.pdf", page_count=2)],
    )
    context = ResearchContext.create(request).model_context()
    prompt = decision_prompt(request, context, must_finalize=False)
    assert '"raw_question": "What is on page 2?"' in prompt
    for section in ("conversation_history", "allowed_scope", "current_turn", "research_state", "capabilities", "budget"):
        assert section in prompt
    assert "data_base64" not in prompt
    assert "document_revision" not in prompt
    assert "scope_fingerprint" in prompt


def test_budget_state_is_explicit_in_finalize_prompt():
    request = TurnRequest(turn_id="t", conversation_id="c", question="q", scope_doc_ids=["doc_1"])
    context = ResearchContext.create(request).model_context()
    context["budget"]["stop_reason"] = "no_progress_limit"
    prompt = decision_prompt(request, context, must_finalize=True)
    assert '"must_finalize": true' in prompt
    assert "no_progress_limit" in prompt

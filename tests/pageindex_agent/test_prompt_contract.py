from pageindex_agent.research.prompts import FINALIZE_PROMPT, RESEARCH_FUNCTION_PROMPT
from pageindex_agent.config import ModelProfile


def test_function_prompt_describes_autonomous_ledger_and_source_contract():
    for value in (
        "The Ledger is optional",
        "manage_research_ledger",
        "evidence_task_ids",
        "current_evidence",
        "history_evidence",
        "history_recall",
        "model_judgment",
        "Navigation is never",
        "rr_* means a response requirement",
        "choose exactly one form",
        "Document revisions, pagination positions, page sizes, and token budgets",
        "continuation_id",
        "error.details.allowed_fields",
        "search.doc_ids selects a non-empty unique subset",
        "document_matches are planning metadata only",
        "both bm25_query and semantic_query",
        "bm25_query should keep exact",
        "semantic_query should",
        "The two queries may be identical",
        "authoritative_recovery_state",
        "Continue only open",
    ):
        assert value in RESEARCH_FUNCTION_PROMPT
    assert "QueryPlan" not in RESEARCH_FUNCTION_PROMPT
    assert "claim_type" not in RESEARCH_FUNCTION_PROMPT


def test_finalize_prompt_allows_closure_and_requires_answer_repair():
    assert "Close open rr_* requirements" in FINALIZE_PROMPT
    assert "close open et_* tasks" in FINALIZE_PROMPT
    assert "submit_answer" in FINALIZE_PROMPT
    assert "Do not submit Ledger IDs" in FINALIZE_PROMPT


def test_research_protocol_versions_match_current_prompt_and_tools():
    profile = ModelProfile(model="test-model")

    assert profile.tool_schema_version == "research-tools.v6"
    assert profile.prompt_version == "research-prompt.v8"

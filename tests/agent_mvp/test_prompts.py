from examples.react_agent.prompts import (
    FINALIZE_PROMPT,
    QUERY_PLANNER_PROMPT,
    REACT_PROMPT,
)


def test_react_prompt_enforces_sequential_independent_tool_calls() -> None:
    assert "one or more independent tool calls" in REACT_PROMPT
    assert "strictly in the returned order, one at a time" in REACT_PROMPT
    assert "one sibling's result" in REACT_PROMPT
    assert "already present in the replay" in REACT_PROMPT
    assert "list arguments" in REACT_PROMPT
    assert "must contain no tool call" in REACT_PROMPT


def test_react_prompt_separates_navigation_evidence_and_citations() -> None:
    for term in (
        "root_nodes",
        "read_node_text",
        "node_id",
        "evidence_id",
        "observation_id",
        "doc_id",
        "document_revision",
        "insufficient_evidence",
    ):
        assert term in REACT_PROMPT

    assert "never final evidence" in REACT_PROMPT.lower()
    assert "Never invent, shorten, renumber, transform, or infer" in REACT_PROMPT


def test_react_prompt_does_not_treat_missing_visual_items_as_no_visuals() -> None:
    assert "direct-owner visual locators" in REACT_PROMPT
    assert "Missing visual_items does not prove" in REACT_PROMPT
    for term in (
        "visual_intent",
        "parent navigation",
        "common ancestor",
        "read_node_text",
        "view_pages",
        "view_assets",
    ):
        assert term in REACT_PROMPT


def test_finalize_prompt_repeats_evidence_boundary_rules() -> None:
    for term in (
        "root_nodes",
        "node_id",
        "evidence_id",
        "observation_id",
        "doc_id",
        "document_revision",
        "insufficient_evidence",
    ):
        assert term in FINALIZE_PROMPT

    assert "are not evidence" in FINALIZE_PROMPT
    assert "no supporting observations" in FINALIZE_PROMPT


def test_query_planner_requires_evidence_after_navigation() -> None:
    assert "evidence-reading stage" in QUERY_PLANNER_PROMPT
    assert "multi-document questions" in QUERY_PLANNER_PROMPT
    assert "never be treated as belonging to another document" in QUERY_PLANNER_PROMPT

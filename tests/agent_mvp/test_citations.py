from __future__ import annotations

import pytest

from examples.react_agent.citations import (
    CitationRegistry,
    render_answer,
    validate_answer,
)
from examples.react_agent.contracts import AnswerBlock, Citation, FinalAnswer
from examples.react_agent.state import AgentRunState


REVISION = "sha256:" + "a" * 64


def page_citation(citation_id: str = "cite_001") -> Citation:
    return Citation(
        citation_id=citation_id,
        source_kind="pdf_page",
        doc_id="doc-a",
        document_revision=REVISION,
        document_name="Guide.pdf",
        node_id="n1",
        physical_page=12,
    )


def answered(evidence_id: str = "obs_001") -> FinalAnswer:
    return FinalAnswer(
        status="answered",
        answer_blocks=[
            AnswerBlock(
                text="The limit is 10.",
                evidence_ids=[evidence_id],
                claim_type="direct",
            )
        ],
        limitations=[],
        covered_aspects=["limit"],
        missing_aspects=[],
        unresolved_conflicts=[],
    )


def test_validate_answer_accepts_registered_page_citation() -> None:
    registry = CitationRegistry()
    registry.accept_observation(
        "obs_001",
        [
            {
                key: value
                for key, value in page_citation().model_dump().items()
                if key != "citation_id"
            }
        ],
    )

    answer = answered()

    validate_answer(answer, registry)
    assert "Guide.pdf，第 12 页" in render_answer(answer, registry)


def test_validate_answer_rejects_unaccepted_observation() -> None:
    with pytest.raises(ValueError, match="obs_999"):
        validate_answer(answered("obs_999"), CitationRegistry())


def test_registry_allocates_ids_and_deduplicates_source_identity() -> None:
    registry = CitationRegistry()
    values = {
        "source_kind": "markdown_lines",
        "doc_id": "doc-a",
        "document_revision": REVISION,
        "document_name": "Guide.md",
        "node_id": "n1",
        "start_line": 4,
        "end_line": 8,
    }

    first = registry.create(**values)
    duplicate = registry.create(**values)

    assert first.citation_id == "cite_001"
    assert duplicate is first
    assert len(registry) == 1


def test_registry_rejects_citation_id_reuse_for_other_evidence() -> None:
    registry = CitationRegistry()
    registry.accept_observation(
        "obs_001",
        [
            {
                key: value
                for key, value in page_citation().model_dump().items()
                if key != "citation_id"
            }
        ],
    )

    with pytest.raises(ValueError, match="already identifies"):
        registry.add(
            page_citation().model_copy(
                update={"node_id": "n2", "physical_page": 13}
            )
        )


def test_answered_rejects_missing_aspects() -> None:
    registry = CitationRegistry()
    registry.add(page_citation())
    answer = answered().model_copy(update={"missing_aspects": ["exception"]})

    with pytest.raises(ValueError, match="missing_aspects"):
        validate_answer(answer, registry)


def test_insufficient_evidence_requires_limitation_or_missing_aspect() -> None:
    answer = FinalAnswer(status="insufficient_evidence")

    with pytest.raises(ValueError, match="limitation or missing aspect"):
        validate_answer(answer, CitationRegistry())


def test_agent_run_state_owns_an_independent_citation_registry() -> None:
    first = AgentRunState(run_id="run-1", original_question="one")
    second = AgentRunState(run_id="run-2", original_question="two")
    first.citations.add(page_citation())

    assert len(first.citations) == 1
    assert len(second.citations) == 0

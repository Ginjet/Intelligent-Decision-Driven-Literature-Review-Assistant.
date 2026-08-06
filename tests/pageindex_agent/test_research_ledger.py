from __future__ import annotations

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.contracts import (
    AnswerBlock,
    LedgerItemInput,
    ManageResearchLedgerArguments,
    ResearchItemDisposition,
    ResearchLedger,
    SubmitAnswerArguments,
)
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import (
    ResearchContext,
    ResearchContractError,
    derive_research_status,
)
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_ledger",
        conversation_id="conversation_ledger",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="md",
                doc_name="notes.md",
                line_count=12,
            )
        ],
    )


def _constraint(*, lifecycle: str = "terminal", disposition: str | None = "supported") -> dict[str, object]:
    return {
        "item_id": "constraint_1",
        "kind": "user_constraint",
        "requirement": "answer the deadline question",
        "source_text": "What is the deadline?",
        "normalized_requirement": "report the deadline",
        "research_question": None,
        "evidence_requirement": None,
        "lifecycle": lifecycle,
        "disposition": disposition,
        "evidence_ids": [],
        "missing": "",
        "completion_basis": "The current question is self-contained.",
    }


def _research(*, item_id: str = "research_1", lifecycle: str = "terminal", disposition: str | None = "supported") -> dict[str, object]:
    return {
        "item_id": item_id,
        "kind": "research_item",
        "requirement": "find the deadline in the document",
        "source_text": None,
        "normalized_requirement": None,
        "research_question": "What deadline does the document state?",
        "evidence_requirement": "A current Markdown line observation",
        "lifecycle": lifecycle,
        "disposition": disposition,
        "evidence_ids": [],
        "missing": "",
        "completion_basis": "The requested document lines were read.",
    }


def test_ledger_contract_allows_one_mixed_flat_project_set() -> None:
    arguments = ManageResearchLedgerArguments(
        objective="track coverage",
        action="create",
        items=[_constraint(), _research()],
        audit_events=[],
    )
    assert [item.kind for item in arguments.items] == ["user_constraint", "research_item"]
    assert arguments.items[0].source_text == "What is the deadline?"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([ResearchItemDisposition(item_id="a", disposition="supported", completion_basis="evidence")], "complete"),
        ([ResearchItemDisposition(item_id="a", disposition="supported", completion_basis="evidence"), ResearchItemDisposition(item_id="b", disposition="blocked", completion_basis="tool failed", missing="pageindex_unavailable")], "partial"),
        ([ResearchItemDisposition(item_id="a", disposition="insufficient", completion_basis="budget", missing="more evidence")], "insufficient"),
    ],
)
def test_status_is_derived_from_all_dispositions(values, expected) -> None:
    assert derive_research_status(values) == expected


def test_manage_ledger_revision_preserves_old_items_and_audit() -> None:
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute("manage_research_ledger", {"objective": "create", "action": "create", "items": [_research()], "audit_events": []})
    revised = _research(item_id="research_2")
    result = tools.execute(
        "manage_research_ledger",
        {
            "objective": "split",
            "action": "revise",
            "items": [_research(), revised],
            "audit_events": [
                {
                    "event_id": "split_1",
                    "version": 2,
                    "operation": "split",
                    "affected_item_ids": ["research_1"],
                    "replacement_item_ids": ["research_2"],
                    "note": "split the broad question",
                }
            ],
        },
    )
    assert result["status"] == "progress"
    assert context.control.ledger is not None
    assert context.control.ledger.version == 2
    assert {item.item_id for item in context.control.ledger.items} == {"research_1", "research_2"}
    assert [event.operation for event in context.control.revision_events] == ["create", "split"]

    rejected = tools.execute(
        "manage_research_ledger",
        {"objective": "delete", "action": "revise", "items": [revised], "audit_events": []},
    )
    assert rejected["status"] == "error"
    assert rejected["error"]["code"] == "invalid_ledger_revision"


def test_finalization_requires_ledger_and_terminal_coverage() -> None:
    context = ResearchContext.create(_request())
    answer = SubmitAnswerArguments(
        research_status="complete",
        answer_blocks=[AnswerBlock(text="The deadline is 30 June.", evidence_ids=["obs_001"])],
        research_item_dispositions=[],
        limitations=[],
        missing_aspects=[],
    )
    with pytest.raises(ResearchContractError, match="Ledger"):
        ResearchTurnRunner._finalize_submission(context, answer)

    context.control.set_ledger(
        ResearchLedger(ledger_id="ledger_1", version=1, items=[LedgerItemInput.model_validate(_research(lifecycle="pending", disposition=None))])
    )
    with pytest.raises(ResearchContractError, match="terminal"):
        ResearchTurnRunner._finalize_submission(
            context,
            SubmitAnswerArguments(
                research_status="complete",
                answer_blocks=[AnswerBlock(text="The deadline is 30 June.", evidence_ids=["obs_001"])],
                research_item_dispositions=[{"item_id": "research_1", "disposition": "supported", "completion_basis": "context", "evidence_ids": ["obs_001"], "missing": ""}],
                limitations=[],
                missing_aspects=[],
            ),
        )


def test_context_only_cannot_claim_document_facts() -> None:
    context = ResearchContext.create(_request())
    context.control.set_ledger(ResearchLedger(ledger_id="ledger_1", version=1, items=[LedgerItemInput.model_validate(_constraint())]))
    with pytest.raises(ResearchContractError, match="Context-only"):
        ResearchTurnRunner._finalize_submission(
            context,
            SubmitAnswerArguments(
                research_status="complete",
                answer_blocks=[AnswerBlock(text="The document says page 3 is complete.", claim_type="context_only")],
                research_item_dispositions=[{"item_id": "constraint_1", "disposition": "supported", "completion_basis": "context", "evidence_ids": [], "missing": ""}],
                limitations=[],
                missing_aspects=[],
            ),
        )

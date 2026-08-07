from __future__ import annotations

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.contracts import AnswerBlock, ManageResearchLedgerArguments, SubmitAnswerArguments
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext, derive_research_status
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_ledger",
        conversation_id="conversation_ledger",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=12)],
    )


def test_ledger_input_is_incremental_and_system_owned():
    arguments = ManageResearchLedgerArguments(
        objective="track coverage",
        action="create",
        new_items=[{"kind": "response_requirement", "text": "answer directly"}, {"kind": "evidence_task", "text": "find the deadline"}],
        updates=[],
    )
    assert [item.kind for item in arguments.new_items] == ["response_requirement", "evidence_task"]
    with pytest.raises(ValueError):
        ManageResearchLedgerArguments(objective="bad", action="create", new_items=[], updates=[])


def test_ledger_ids_versions_and_terminal_replay_are_system_managed():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    created = tools.execute(
        "manage_research_ledger",
        {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "find deadline"}], "updates": []},
    )
    ledger = context.control.ledger
    assert created["status"] == "progress"
    assert ledger is not None
    assert ledger.ledger_id == "ledger_001"
    assert ledger.version == 1
    assert ledger.items[0].item_id == "et_001"

    added = tools.execute(
        "manage_research_ledger",
        {"objective": "track constraint", "action": "add", "new_items": [{"kind": "response_requirement", "text": "include a concise answer"}], "updates": []},
    )
    assert added["status"] == "progress"
    assert context.control.ledger is not None
    assert context.control.ledger.version == 2
    assert [item.item_id for item in context.control.ledger.items] == ["et_001", "rr_001"]

    update = {"item_id": "et_001", "status": "insufficient", "resolution": "No usable text was found.", "reason": "The available pages do not contain the answer.", "evidence_ids": [], "history_citation_refs": []}
    tools.execute("manage_research_ledger", {"objective": "close task", "action": "update", "new_items": [], "updates": [update]})
    version = context.control.ledger.version
    replay = tools.execute("manage_research_ledger", {"objective": "replay close", "action": "update", "new_items": [], "updates": [update]})
    assert replay["status"] == "progress"
    assert context.control.ledger.version == version


@pytest.mark.parametrize(
    ("item_id", "status", "allowed"),
    [
        ("rr_001", "supported", "satisfied, unsatisfied, cancelled"),
        ("et_001", "satisfied", "supported, conflicted, insufficient, blocked, cancelled"),
    ],
)
def test_ledger_kind_mismatch_returns_actionable_status_rules(item_id, status, allowed):
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "track",
            "action": "create",
            "new_items": [
                {"kind": "response_requirement", "text": "answer directly"},
                {"kind": "evidence_task", "text": "find the deadline"},
            ],
            "updates": [],
        },
    )

    result = tools.execute(
        "manage_research_ledger",
        {
            "objective": "close item",
            "action": "update",
            "new_items": [],
            "updates": [
                {
                    "item_id": item_id,
                    "status": status,
                    "resolution": "done",
                    "reason": "",
                    "evidence_ids": [],
                    "history_citation_refs": [],
                }
            ],
        },
    )

    assert result["error"]["code"] == "invalid_ledger_revision"
    assert item_id in result["error"]["message"]
    assert f"Allowed statuses: {allowed}." in result["error"]["message"]


def test_negative_ledger_disposition_explains_required_reason():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "track",
            "action": "create",
            "new_items": [{"kind": "response_requirement", "text": "answer directly"}],
            "updates": [],
        },
    )

    result = tools.execute(
        "manage_research_ledger",
        {
            "objective": "close item",
            "action": "update",
            "new_items": [],
            "updates": [
                {
                    "item_id": "rr_001",
                    "status": "unsatisfied",
                    "resolution": "not answered",
                    "reason": "",
                    "evidence_ids": [],
                    "history_citation_refs": [],
                }
            ],
        },
    )

    assert result["error"]["code"] == "invalid_ledger_revision"
    assert result["error"]["message"] == "rr_001 status 'unsatisfied' requires a non-empty reason."


def test_status_ignores_cancelled_items_and_requires_positive_or_negative_state():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "response_requirement", "text": "answer"}], "updates": []})
    assert derive_research_status(context.control.all_items()) == "insufficient"
    tools.execute("manage_research_ledger", {"objective": "cancel", "action": "update", "new_items": [], "updates": [{"item_id": "rr_001", "status": "cancelled", "resolution": "Not applicable.", "reason": "The user question is self-contained.", "evidence_ids": [], "history_citation_refs": []}]})
    assert derive_research_status(context.control.all_items()) == "insufficient"


def test_supported_task_requires_linked_observation_and_final_answer_generates_citation():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "find deadline"}], "updates": []})
    observation = context.observations.add(
        source_kind="markdown_lines",
        source_ref={"doc_id": "doc_1", "document_revision": REVISION, "start_line": 2, "end_line": 4},
        text="The reporting deadline is 30 June.",
        document_name="notes.md",
    ).observation
    context.evidence_links.append({"observation_id": observation.observation_id, "evidence_task_id": "et_001", "source_call_id": "read_1"})
    tools.execute("manage_research_ledger", {"objective": "close", "action": "update", "new_items": [], "updates": [{"item_id": "et_001", "status": "supported", "resolution": "The text states the deadline.", "reason": "", "evidence_ids": [observation.observation_id], "history_citation_refs": []}]})
    result = ResearchTurnRunner._finalize_submission(
        context,
        SubmitAnswerArguments(answer_blocks=[AnswerBlock(text="30 June", source="current_evidence", evidence_ids=[observation.observation_id], history_message_ids=[], history_citation_refs=[])], limitations=[]),
    )
    assert result.outcome == "answered"
    assert result.assistant_content == "30 June [cite_001]"
    assert result.answer_blocks[0].source == "current_evidence"


def test_open_ledger_rejects_terminal_submission_with_structured_issue():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "response_requirement", "text": "answer"}], "updates": []})
    with pytest.raises(Exception) as error:
        ResearchTurnRunner._finalize_submission(context, SubmitAnswerArguments(answer_blocks=[AnswerBlock(text="answer", source="model_judgment", evidence_ids=[], history_message_ids=[], history_citation_refs=[])], limitations=[]))
    assert getattr(error.value, "issues")[0]["code"] == "item_still_open"


def test_model_judgment_can_answer_without_a_ledger():
    context = ResearchContext.create(_request())
    result = ResearchTurnRunner._finalize_submission(
        context,
        SubmitAnswerArguments(answer_blocks=[AnswerBlock(text="The question is self-contained.", source="model_judgment", evidence_ids=[], history_message_ids=[], history_citation_refs=[])], limitations=[]),
    )
    assert result.research_status == "complete"
    assert result.outcome == "answered"

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from pageindex_agent.domain import DocumentSummary, ResearchLimits, TurnRequest
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep
from pageindex_agent.research.checkpoint import (
    RecoveryContext,
    restore_context,
    snapshot_context,
)
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch


REVISION = "sha256:" + "a" * 64


def _request(turn_id: str, conversation_id: str) -> TurnRequest:
    return TurnRequest(
        turn_id=turn_id,
        conversation_id=conversation_id,
        question="Which deadline is specified?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="md",
                doc_name="paper.md",
                line_count=20,
            )
        ],
        limits=ResearchLimits(),
    )


def test_research_context_snapshot_round_trips_without_attachment_bytes():
    request = _request("turn_1", "conv_1")
    context = ResearchContext.create(request)
    context.objectives.append("find the deadline")
    context.executed_tool_calls.update(
        {
            ("search", "deadline", ("doc_1",)),
            (
                "read_text",
                (
                    ("doc_id", "doc_1"),
                    ("document_revision", REVISION),
                    ("node_id", "0001"),
                ),
            ),
        }
    )
    context.budget.try_consume("read_text", "read:doc_1:1:3")
    context.observations.add(
        source_kind="markdown_lines",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 1,
            "end_line": 3,
        },
        text="The report is due within thirty days.",
        document_name="paper.md",
    )
    context.attachments.add(
        attachment_ref="att_1",
        source_ref={"doc_id": "doc_1", "document_revision": REVISION, "physical_page": 1},
        media_type="image/png",
        data_base64="a" * 1024,
        observation_id="obs_1",
    )

    snapshot = snapshot_context(context, {"attempt_id": "attempt_1", "profile_snapshot": {"model": "test"}})
    restored = restore_context(request, snapshot)
    restored_snapshot = snapshot_context(restored, {"attempt_id": "attempt_1", "profile_snapshot": {"model": "test"}})

    assert restored_snapshot.model_dump(mode="json") == snapshot.model_dump(mode="json")
    assert "data_base64" not in snapshot.model_dump_json()
    assert restored.budget.billed_operation_keys == {"read:doc_1:1:3"}
    assert restored.executed_tool_calls == context.executed_tool_calls
    assert list(restored.observations.items) == ["obs_001"]


def test_recovery_projection_reuses_ledger_and_groups_existing_task_evidence():
    request = _request("turn_projection", "conv_projection")
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "track both tasks",
            "action": "create",
            "new_items": [
                {"kind": "evidence_task", "text": "find the deadline"},
                {"kind": "evidence_task", "text": "find the approval rule"},
            ],
            "updates": [],
        },
    )
    deadline = context.observations.add(
        source_kind="markdown_lines",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 1,
            "end_line": 3,
        },
        text="The report is due within thirty days.",
        document_name="paper.md",
    ).observation
    approval = context.observations.add(
        source_kind="markdown_lines",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 4,
            "end_line": 6,
        },
        text="Written approval is required.",
        document_name="paper.md",
    ).observation
    context.evidence_links.extend(
        [
            {
                "observation_id": deadline.observation_id,
                "evidence_task_id": "et_001",
                "source_call_id": "read_1",
            },
            {
                "observation_id": approval.observation_id,
                "evidence_task_id": "et_002",
                "source_call_id": "read_2",
            },
        ]
    )
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "close the deadline task",
            "action": "update",
            "new_items": [],
            "updates": [
                {
                    "item_id": "et_001",
                    "status": "supported",
                    "resolution": "The deadline is stated in the text.",
                    "reason": "",
                    "evidence_ids": [deadline.observation_id],
                    "history_citation_refs": [],
                }
            ],
        },
    )
    assert context.budget.try_consume("search", "search:approval")
    tools.execute(
        "search",
        {
            "call_id": "search_1",
            "objective": "find approval context",
            "bm25_query": "written approval",
            "semantic_query": "which approval is required",
            "doc_ids": ["doc_1"],
            "evidence_task_ids": ["et_002"],
        },
    )

    restored = restore_context(
        request,
        snapshot_context(context, {"attempt_id": "attempt_projection"}),
    )
    projected = restored.recovery_model_context(reason="manual_continue")

    assert projected["type"] == "authoritative_recovery_state"
    assert projected["ledger"]["ledger_id"] == "ledger_001"
    assert [item["status"] for item in projected["ledger"]["items"]] == [
        "supported",
        "open",
    ]
    assert "created_at" not in projected["ledger"]["items"][0]
    evidence = {
        item["evidence_task_id"]: item["observations"]
        for item in projected["evidence_by_task"]
    }
    assert evidence["et_001"][0]["text"] == "The report is due within thirty days."
    assert evidence["et_002"][0]["text"] == "Written approval is required."
    assert "document_revision" not in evidence["et_001"][0]["source_ref"]
    assert projected["active_navigation"]["handles"][0]["handle"] == "h_001"
    assert projected["control"]["remaining_evidence_actions"] == 11


def test_recovered_runner_can_submit_answer_with_checkpoint_evidence():
    request = _request("turn_answer", "conv_answer")
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, formal=True)
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "track the answer",
            "action": "create",
            "new_items": [
                {"kind": "evidence_task", "text": "find the deadline"}
            ],
            "updates": [],
        },
    )
    observation = context.observations.add(
        source_kind="markdown_lines",
        source_ref={
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 1,
            "end_line": 3,
        },
        text="The report is due within thirty days.",
        document_name="paper.md",
    ).observation
    context.evidence_links.append(
        {
            "observation_id": observation.observation_id,
            "evidence_task_id": "et_001",
            "source_call_id": "read_1",
        }
    )
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "close the answer",
            "action": "update",
            "new_items": [],
            "updates": [
                {
                    "item_id": "et_001",
                    "status": "supported",
                    "resolution": "The text states a thirty-day deadline.",
                    "reason": "",
                    "evidence_ids": [observation.observation_id],
                    "history_citation_refs": [],
                }
            ],
        },
    )
    restored = restore_context(
        request,
        snapshot_context(context, {"attempt_id": "attempt_answer"}),
    )

    class RecoveryAnswerSession:
        vision = False

        def configure_turn(self, _request, model_context, *, tools=()):
            self.recovery_state = model_context["recovery_state"]

        def next_step(self, _step_input):
            recovered = self.recovery_state["evidence_by_task"][0][
                "observations"
            ][0]
            return ModelStep(
                status="completed",
                function_calls=(
                    ModelFunctionCall(
                        call_id="answer_1",
                        name="submit_answer",
                        arguments={
                            "answer_blocks": [
                                {
                                    "text": "The report is due within thirty days.",
                                    "source": "current_evidence",
                                    "evidence_ids": [recovered["observation_id"]],
                                    "history_message_ids": [],
                                    "history_citation_refs": [],
                                }
                            ],
                            "limitations": [],
                        },
                    ),
                ),
            )

        def close(self):
            pass

    result = ResearchTurnRunner(
        FakeResearch(), RecoveryAnswerSession
    ).run(
        request,
        restored_context=restored,
        recovery_context=RecoveryContext(
            reason="error_recovery",
            source_attempt_id="attempt_answer",
            target_attempt_id="attempt_answer_2",
        ),
    )

    assert result.outcome == "answered"
    assert result.assistant_content == (
        "The report is due within thirty days. [cite_001]"
    )
    assert result.citations[0].start_line == 1


def test_snapshot_has_a_hard_total_byte_limit():
    request = _request("turn_2", "conv_2")
    context = ResearchContext.create(request)
    context.objectives.append("x" * 1000)

    with pytest.raises(ValueError, match="byte limit"):
        snapshot_context(context, {"attempt_id": "attempt_2"}, max_bytes=512)


def test_sqlite_checkpoint_survives_reopen_and_creates_next_attempt(tmp_path):
    path = tmp_path / "agent.db"
    repository = SQLiteConversationRepository(path)
    conversation = repository.create_conversation("Recovery")
    turn, attempt = repository.begin_turn_with_attempt(
        conversation.conversation_id,
        "Which deadline is specified?",
        ["doc_1"],
        profile_snapshot={"model": "scripted"},
    )
    request = _request(turn.turn_id, conversation.conversation_id)
    snapshot = snapshot_context(
        ResearchContext.create(request),
        {"attempt_id": attempt.attempt_id, "profile_snapshot": {"model": "scripted"}},
    )
    repository.commit_stable_checkpoint(
        attempt.attempt_id,
        snapshot.model_dump(mode="json"),
        revision_fingerprint=snapshot.document_revisions["doc_1"],
        boundary="tool_result",
    )
    repository.pause_attempt(attempt.attempt_id)
    repository.close()

    reopened = SQLiteConversationRepository(path)
    checkpoint = reopened.load_latest_checkpoint(attempt.attempt_id)
    assert checkpoint is not None
    restored = restore_context(
        request,
        checkpoint.state,
        RecoveryContext(
            reason="manual_continue",
            source_attempt_id=attempt.attempt_id,
            target_attempt_id=f"attempt_{turn.turn_id}_002",
        ),
    )
    successor = reopened.create_recovery_attempt(
        turn.turn_id,
        attempt.attempt_id,
        resume_reason="manual_continue",
        profile_snapshot={"model": "scripted"},
        checkpoint=snapshot.model_dump(mode="json"),
    )

    assert successor.attempt_number == 2
    assert successor.source_attempt_id == attempt.attempt_id
    assert successor.profile_snapshot == {"model": "scripted"}
    assert restored.budget.evidence_actions_used == 0
    assert reopened.latest_attempt(turn.turn_id).attempt_id == successor.attempt_id
    events = reopened.list_turn_events(turn.turn_id)
    assert [item.kind for item in events] == ["checkpoint", "paused", "checkpoint"]
    assert events[0].payload["boundary"] == "tool_result"
    assert events[1].payload["status"] == "paused"
    assert events[2].payload["boundary"] == "recovery_restored"
    reopened.close()


def test_concurrent_recovery_allocates_at_most_one_successor(tmp_path):
    path = tmp_path / "agent.db"
    first = SQLiteConversationRepository(path)
    conversation = first.create_conversation("Concurrent")
    turn, attempt = first.begin_turn_with_attempt(
        conversation.conversation_id,
        "Question",
        ["doc_1"],
        initial_checkpoint={"state": "ready"},
    )
    first.pause_attempt(attempt.attempt_id)
    second = SQLiteConversationRepository(path)

    def recover(repository: SQLiteConversationRepository):
        try:
            return repository.create_recovery_attempt(turn.turn_id, attempt.attempt_id)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        values = list(executor.map(recover, (first, second)))

    assert sum(value is not None for value in values) == 1
    assert len(first.list_attempts(turn.turn_id)) == 2
    first.close()
    second.close()


def test_recovery_without_checkpoint_does_not_create_an_attempt(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    conversation = repository.create_conversation("No checkpoint")
    turn, attempt = repository.begin_turn_with_attempt(
        conversation.conversation_id,
        "Question",
        ["doc_1"],
    )
    repository.set_attempt_status(attempt.attempt_id, "error", error_code="provider_unavailable")
    with pytest.raises(ValueError, match="checkpoint"):
        repository.create_recovery_attempt(turn.turn_id, attempt.attempt_id)
    assert len(repository.list_attempts(turn.turn_id)) == 1
    repository.close()

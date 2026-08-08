from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from pageindex_agent.domain import DocumentSummary, ResearchLimits, TurnRequest
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository
from pageindex_agent.research.checkpoint import (
    RecoveryContext,
    restore_context,
    snapshot_context,
)
from pageindex_agent.research.state import ResearchContext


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

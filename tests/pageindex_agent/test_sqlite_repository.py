from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

from pageindex_agent.domain import ProgressRecord, ResolvedTurnContext, TurnResult
from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository


def test_repository_supports_streamlit_rerun_threads(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(repository.create_conversation, f"Research {index}")
                for index in range(4)
            ]
            conversations = [future.result() for future in futures]

        assert {item.title for item in conversations} == {
            "Research 0",
            "Research 1",
            "Research 2",
            "Research 3",
        }
        assert len(repository.list_conversations()) == 4
    finally:
        repository.close()


def test_repository_deletes_conversations_and_cascades_turn_data(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        first = repository.create_conversation("First")
        second = repository.create_conversation("Second")
        third = repository.create_conversation("Third")
        first_turn = repository.begin_turn(first.conversation_id, "Question 1", [])
        second_turn = repository.begin_turn(second.conversation_id, "Question 2", [])

        deleted = repository.delete_conversations(
            [first.conversation_id, first.conversation_id, "missing"]
        )

        assert deleted == 1
        assert {
            item.conversation_id for item in repository.list_conversations()
        } == {third.conversation_id, second.conversation_id}
        assert repository.get_turn(first_turn.turn_id) is None
        assert repository.get_turn(second_turn.turn_id) is not None
    finally:
        repository.close()


def test_repository_persists_progress_events(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        conversation = repository.create_conversation("Research")
        turn = repository.begin_turn(conversation.conversation_id, "question", [])
        events = [
            ProgressRecord(kind="phase", message="正在查询"),
            ProgressRecord(kind="output", message="现在输出结果"),
        ]

        completed = repository.complete_turn(
            turn.turn_id,
            TurnResult(outcome="answered", assistant_content="Answer"),
            events,
        )

        assert completed.progress_events == events
        assert repository.get_turn(turn.turn_id).progress_events == events
    finally:
        repository.close()


def test_repository_persists_resolved_context_in_public_history(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        conversation = repository.create_conversation("Context")
        turn = repository.begin_turn(
            conversation.conversation_id,
            "SDCN 的主要实验图在哪里？",
            ["doc_sdcn"],
        )
        context = ResolvedTurnContext(
            dialogue_act="new_topic",
            resolved_question="SDCN 的主要实验图在哪里？",
            active_document_ids=["doc_sdcn"],
            active_topic="主要实验图",
            confidence=1.0,
        )

        updated = repository.set_turn_context(turn.turn_id, context)
        repository.complete_turn(
            turn.turn_id,
            TurnResult(outcome="answered", assistant_content="第 8 页。"),
        )

        assert updated.resolved_context == context
        assert repository.public_history(conversation.conversation_id)[0].resolved_context == context
    finally:
        repository.close()


def test_repository_migrates_existing_turn_table_for_progress_events(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE conversations (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            scope_doc_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE turns (
            turn_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            turn_number INTEGER NOT NULL,
            retry_of_turn_id TEXT,
            status TEXT NOT NULL,
            scope_doc_ids_json TEXT NOT NULL,
            outcome TEXT,
            stop_reason TEXT,
            observed_revisions_json TEXT,
            failure_code TEXT,
            retryable INTEGER,
            public_message TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE TABLE messages (
            message_id TEXT PRIMARY KEY,
            turn_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            citations_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        """
    )
    connection.close()

    repository = SQLiteConversationRepository(path)
    try:
        conversation = repository.create_conversation("Legacy research")
        turn = repository.begin_turn(conversation.conversation_id, "question", [])
        event = ProgressRecord(kind="complete", message="研究完成")
        repository.complete_turn(
            turn.turn_id,
            TurnResult(outcome="answered", assistant_content="Answer"),
            [event],
        )

        assert repository.get_turn(turn.turn_id).progress_events == [event]
    finally:
        repository.close()


def test_repository_reads_turn_summaries_and_message_windows(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        conversation = repository.create_conversation("Long research")
        for index in range(12):
            turn = repository.begin_turn(
                conversation.conversation_id,
                f"Question {index + 1}",
                [],
            )
            repository.complete_turn(
                turn.turn_id,
                TurnResult(
                    outcome="answered",
                    assistant_content=f"Answer {index + 1}",
                ),
            )

        summaries = repository.list_turn_summaries(conversation.conversation_id)
        turns = repository.list_turns_window(conversation.conversation_id, 5, 4)
        messages = repository.list_messages_window(conversation.conversation_id, 5, 4)

        assert len(summaries) == 12
        assert [item.turn_number for item in summaries] == list(range(1, 13))
        assert [item.question for item in summaries[:2]] == ["Question 1", "Question 2"]
        assert [item.turn_number for item in turns] == [6, 7, 8, 9]
        assert [item.content for item in messages] == [
            "Question 6",
            "Answer 6",
            "Question 7",
            "Answer 7",
            "Question 8",
            "Answer 8",
            "Question 9",
            "Answer 9",
        ]
    finally:
        repository.close()

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

from pageindex_agent.domain import ProgressRecord, TurnResult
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

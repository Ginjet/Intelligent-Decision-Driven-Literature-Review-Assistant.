"""Small SQLite repository for durable local research facts."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from functools import wraps
from pathlib import Path
from threading import RLock

from ..domain import (
    CitationSnapshot,
    Conversation,
    Message,
    PublicFailure,
    ProgressRecord,
    RecentTurn,
    ResolvedTurnContext,
    TurnRecord,
    TurnSummary,
    TurnResult,
    utc_now,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    scope_doc_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    turn_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    turn_number INTEGER NOT NULL,
    retry_of_turn_id TEXT,
    status TEXT NOT NULL,
    scope_doc_ids_json TEXT NOT NULL,
    resolved_context_json TEXT,
    outcome TEXT,
    research_status TEXT,
    stop_reason TEXT,
    observed_revisions_json TEXT,
    progress_events_json TEXT NOT NULL DEFAULT '[]',
    failure_code TEXT,
    retryable INTEGER,
    public_message TEXT,
    public_visibility INTEGER NOT NULL DEFAULT 1,
    replacement_turn_id TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (conversation_id, turn_number)
);
CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (turn_id, role)
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    profile_snapshot_json TEXT NOT NULL DEFAULT '{}',
    checkpoint_ref TEXT,
    error_code TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    schema_version INTEGER NOT NULL,
    revision_fingerprint TEXT NOT NULL,
    state_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (attempt_id, sequence)
);
CREATE TABLE IF NOT EXISTS interaction_trace_events (
    event_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
    attempt_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (attempt_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_turns_conversation_status ON turns(conversation_id, status);
CREATE INDEX IF NOT EXISTS idx_checkpoints_attempt_sequence ON checkpoints(attempt_id, sequence);
CREATE INDEX IF NOT EXISTS idx_trace_turn_attempt_seq ON interaction_trace_events(turn_id, attempt_id, seq);
CREATE TABLE IF NOT EXISTS sse_events (
    event_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data_json TEXT NOT NULL,
    UNIQUE (attempt_id, seq)
);
CREATE TABLE IF NOT EXISTS command_receipts (
    command_id TEXT PRIMARY KEY,
    command_name TEXT NOT NULL,
    target_id TEXT NOT NULL,
    response_json TEXT,
    created_at TEXT NOT NULL
);
"""


def _database_locked(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class SQLiteConversationRepository:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._connection.executescript(SCHEMA)
        columns = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(turns)").fetchall()
        }
        if "progress_events_json" not in columns:
            self._connection.execute(
                "ALTER TABLE turns ADD COLUMN progress_events_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "research_status" not in columns:
            self._connection.execute("ALTER TABLE turns ADD COLUMN research_status TEXT")
        if "public_visibility" not in columns:
            self._connection.execute(
                "ALTER TABLE turns ADD COLUMN public_visibility INTEGER NOT NULL DEFAULT 1"
            )
        if "replacement_turn_id" not in columns:
            self._connection.execute(
                "ALTER TABLE turns ADD COLUMN replacement_turn_id TEXT"
            )
        if "resolved_context_json" not in columns:
            self._connection.execute(
                "ALTER TABLE turns ADD COLUMN resolved_context_json TEXT"
            )
        self._connection.commit()

    @_database_locked
    def close(self) -> None:
        self._connection.close()

    def _conversation(self, row: sqlite3.Row | None) -> Conversation | None:
        if row is None:
            return None
        return Conversation(
            conversation_id=row["conversation_id"],
            title=row["title"],
            scope_doc_ids=json.loads(row["scope_doc_ids_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @_database_locked
    def create_conversation(self, title: str) -> Conversation:
        title = title.strip() or "New research"
        now = utc_now()
        conversation = Conversation(
            conversation_id=f"conv_{uuid.uuid4().hex[:12]}",
            title=title,
            created_at=now,
            updated_at=now,
        )
        with self._connection:
            self._connection.execute(
                "INSERT INTO conversations VALUES (?, ?, ?, ?, ?)",
                (conversation.conversation_id, conversation.title, "[]", now, now),
            )
        return conversation

    @_database_locked
    def list_conversations(self) -> list[Conversation]:
        rows = self._connection.execute(
            "SELECT * FROM conversations ORDER BY updated_at DESC, rowid DESC"
        ).fetchall()
        return [self._conversation(row) for row in rows if row is not None]

    @_database_locked
    def get_conversation(self, conversation_id: str) -> Conversation | None:
        return self._conversation(
            self._connection.execute(
                "SELECT * FROM conversations WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
        )

    @_database_locked
    def rename_conversation(self, conversation_id: str, title: str) -> Conversation:
        if not title.strip():
            raise ValueError("Conversation title cannot be empty")
        with self._connection:
            result = self._connection.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE conversation_id = ?",
                (title.strip(), utc_now(), conversation_id),
            )
            if result.rowcount != 1:
                raise KeyError(conversation_id)
        return self.get_conversation(conversation_id)  # type: ignore[return-value]

    @_database_locked
    def delete_conversation(self, conversation_id: str) -> None:
        with self._connection:
            self._connection.execute("DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,))

    @_database_locked
    def delete_conversations(self, conversation_ids: Sequence[str]) -> int:
        unique_ids = list(dict.fromkeys(item.strip() for item in conversation_ids if item.strip()))
        if not unique_ids:
            return 0
        placeholders = ", ".join("?" for _ in unique_ids)
        with self._connection:
            result = self._connection.execute(
                f"DELETE FROM conversations WHERE conversation_id IN ({placeholders})",
                unique_ids,
            )
        return result.rowcount

    @_database_locked
    def set_scope(self, conversation_id: str, doc_ids: Sequence[str]) -> Conversation:
        unique_ids = list(dict.fromkeys(doc_id.strip() for doc_id in doc_ids if doc_id.strip()))
        with self._connection:
            result = self._connection.execute(
                "UPDATE conversations SET scope_doc_ids_json = ?, updated_at = ? WHERE conversation_id = ?",
                (json.dumps(unique_ids), utc_now(), conversation_id),
            )
            if result.rowcount != 1:
                raise KeyError(conversation_id)
        return self.get_conversation(conversation_id)  # type: ignore[return-value]

    @_database_locked
    def remove_doc_from_scopes(self, doc_id: str) -> None:
        rows = self._connection.execute("SELECT conversation_id, scope_doc_ids_json FROM conversations").fetchall()
        with self._connection:
            for row in rows:
                scope = [item for item in json.loads(row["scope_doc_ids_json"]) if item != doc_id]
                self._connection.execute(
                    "UPDATE conversations SET scope_doc_ids_json = ?, updated_at = ? WHERE conversation_id = ?",
                    (json.dumps(scope), utc_now(), row["conversation_id"]),
                )

    @_database_locked
    def begin_turn(
        self,
        conversation_id: str,
        question: str,
        scope_doc_ids: Sequence[str],
        retry_of_turn_id: str | None = None,
    ) -> TurnRecord:
        conversation = self.get_conversation(conversation_id)
        if conversation is None:
            raise KeyError(conversation_id)
        question = question.strip()
        if not question:
            raise ValueError("Question cannot be empty")
        now = utc_now()
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        scope = list(dict.fromkeys(scope_doc_ids))
        row = self._connection.execute(
            "SELECT COALESCE(MAX(turn_number), 0) + 1 FROM turns WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        turn_number = int(row[0])
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO turns (
                    turn_id, conversation_id, turn_number, retry_of_turn_id, status,
                    scope_doc_ids_json, outcome, stop_reason, observed_revisions_json,
                    progress_events_json, failure_code, retryable, public_message,
                    started_at, finished_at
                ) VALUES (?, ?, ?, ?, 'running', ?, NULL, NULL, ?, ?, NULL, NULL, NULL, ?, NULL)
                """,
                (turn_id, conversation_id, turn_number, retry_of_turn_id, json.dumps(scope), "{}", "[]", now),
            )
            self._connection.execute(
                "INSERT INTO messages VALUES (?, ?, 'user', ?, '[]', ?)",
                (f"msg_{uuid.uuid4().hex[:12]}", turn_id, question, now),
            )
            self._connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE conversation_id = ?", (now, conversation_id)
            )
        return self.get_turn(turn_id)  # type: ignore[return-value]

    def _turn(self, row: sqlite3.Row | None) -> TurnRecord | None:
        if row is None:
            return None
        failure = None
        if row["failure_code"]:
            failure = PublicFailure(
                failure_code=row["failure_code"],
                retryable=bool(row["retryable"]),
                public_message=row["public_message"] or "The turn could not be completed.",
            )
        return TurnRecord(
            turn_id=row["turn_id"],
            conversation_id=row["conversation_id"],
            turn_number=row["turn_number"],
            retry_of_turn_id=row["retry_of_turn_id"],
            status=row["status"],
            scope_doc_ids=json.loads(row["scope_doc_ids_json"]),
            resolved_context=(
                ResolvedTurnContext.model_validate(
                    json.loads(row["resolved_context_json"])
                )
                if row["resolved_context_json"]
                else None
            ),
            outcome=row["outcome"],
            research_status=row["research_status"],
            stop_reason=row["stop_reason"],
            observed_revisions=json.loads(row["observed_revisions_json"] or "{}"),
            progress_events=[
                ProgressRecord.model_validate(item)
                for item in json.loads(row["progress_events_json"] or "[]")
            ],
            failure=failure,
            public_visibility=bool(row["public_visibility"]),
            replacement_turn_id=row["replacement_turn_id"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    @_database_locked
    def get_turn(self, turn_id: str) -> TurnRecord | None:
        return self._turn(self._connection.execute("SELECT * FROM turns WHERE turn_id = ?", (turn_id,)).fetchone())

    @_database_locked
    def set_turn_context(
        self,
        turn_id: str,
        resolved_context: ResolvedTurnContext,
    ) -> TurnRecord:
        payload = json.dumps(
            resolved_context.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET resolved_context_json=? WHERE turn_id=?",
                (payload, turn_id),
            )
            if result.rowcount != 1:
                raise KeyError(turn_id)
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @_database_locked
    def complete_turn(
        self,
        turn_id: str,
        result: TurnResult,
        progress_events: Sequence[ProgressRecord] = (),
    ) -> TurnRecord:
        now = utc_now()
        with self._connection:
            row = self._connection.execute("SELECT conversation_id FROM turns WHERE turn_id = ?", (turn_id,)).fetchone()
            if row is None:
                raise KeyError(turn_id)
            self._connection.execute(
                "UPDATE turns SET status='completed', outcome=?, research_status=?, stop_reason=?, observed_revisions_json=?, progress_events_json=?, finished_at=? WHERE turn_id=?",
                (
                    result.outcome,
                    result.research_status,
                    result.stop_reason,
                    json.dumps(result.observed_revisions),
                    json.dumps([event.model_dump(mode="json") for event in progress_events]),
                    now,
                    turn_id,
                ),
            )
            self._connection.execute(
                "INSERT INTO messages VALUES (?, ?, 'assistant', ?, ?, ?)",
                (f"msg_{uuid.uuid4().hex[:12]}", turn_id, result.assistant_content, json.dumps([citation.model_dump(mode="json") for citation in result.citations]), now),
            )
            self._connection.execute("UPDATE conversations SET updated_at=? WHERE conversation_id=?", (now, row["conversation_id"]))
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @_database_locked
    def fail_turn(
        self,
        turn_id: str,
        failure: PublicFailure,
        progress_events: Sequence[ProgressRecord] = (),
    ) -> TurnRecord:
        now = utc_now()
        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET status='failed', failure_code=?, retryable=?, public_message=?, progress_events_json=?, finished_at=? WHERE turn_id=?",
                (
                    failure.failure_code,
                    int(failure.retryable),
                    failure.public_message,
                    json.dumps([event.model_dump(mode="json") for event in progress_events]),
                    now,
                    turn_id,
                ),
            )
            if result.rowcount != 1:
                raise KeyError(turn_id)
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @_database_locked
    def pause_turn(
        self,
        turn_id: str,
        progress_events: Sequence[ProgressRecord] = (),
    ) -> TurnRecord:
        """Persist a cooperative pause without creating a new public turn."""

        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET status='paused', progress_events_json=? WHERE turn_id=? AND status='running'",
                (json.dumps([event.model_dump(mode="json") for event in progress_events]), turn_id),
            )
            if result.rowcount != 1:
                raise ValueError("Only a running turn can be paused.")
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @_database_locked
    def resume_turn(self, turn_id: str) -> TurnRecord:
        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET status='running', failure_code=NULL, retryable=NULL, public_message=NULL, finished_at=NULL WHERE turn_id=? AND status='paused'",
                (turn_id,),
            )
            if result.rowcount != 1:
                raise ValueError("Only a paused turn can be resumed.")
        return self.get_turn(turn_id)  # type: ignore[return-value]

    @_database_locked
    def mark_turn_rewritten(self, turn_id: str, replacement_turn_id: str) -> None:
        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET public_visibility=0, replacement_turn_id=? WHERE turn_id=?",
                (replacement_turn_id, turn_id),
            )
            if result.rowcount != 1:
                raise KeyError(turn_id)

    @_database_locked
    def create_attempt(
        self,
        attempt_id: str,
        turn_id: str,
        *,
        profile_snapshot: Mapping[str, object] | None = None,
    ) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT OR IGNORE INTO attempts(attempt_id, turn_id, status, profile_snapshot_json, started_at) VALUES (?, ?, 'running', ?, ?)",
                (attempt_id, turn_id, json.dumps(dict(profile_snapshot or {})), utc_now()),
            )

    @_database_locked
    def set_attempt_status(
        self,
        attempt_id: str,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        finished = utc_now() if status in {"paused", "completed", "error", "interrupted"} else None
        with self._connection:
            self._connection.execute(
                "UPDATE attempts SET status=?, error_code=?, error_message=?, finished_at=? WHERE attempt_id=?",
                (status, error_code, error_message, finished, attempt_id),
            )

    @_database_locked
    def mark_running_interrupted(self) -> int:
        now = utc_now()
        with self._connection:
            result = self._connection.execute(
                "UPDATE turns SET status='interrupted', failure_code='internal_error', retryable=1, public_message='The previous run was interrupted.', finished_at=? WHERE status='running'",
                (now,),
            )
        return result.rowcount

    def _message(self, row: sqlite3.Row | None) -> Message | None:
        if row is None:
            return None
        return Message(
            message_id=row["message_id"],
            turn_id=row["turn_id"],
            role=row["role"],
            content=row["content"],
            citations=[CitationSnapshot.model_validate(item) for item in json.loads(row["citations_json"] or "[]")],
            created_at=row["created_at"],
        )

    def _turn_summary(self, row: sqlite3.Row | None) -> TurnSummary | None:
        turn = self._turn(row)
        if turn is None or row is None:
            return None
        return TurnSummary(
            turn_id=turn.turn_id,
            conversation_id=turn.conversation_id,
            turn_number=turn.turn_number,
            retry_of_turn_id=turn.retry_of_turn_id,
            status=turn.status,
            outcome=turn.outcome,
            research_status=turn.research_status,
            failure=turn.failure,
            question=str(row["question"] or ""),
            started_at=turn.started_at,
            finished_at=turn.finished_at,
        )

    @_database_locked
    def get_user_message(self, turn_id: str) -> Message | None:
        return self._message(self._connection.execute("SELECT * FROM messages WHERE turn_id=? AND role='user'", (turn_id,)).fetchone())

    @_database_locked
    def list_messages(self, conversation_id: str) -> list[Message]:
        rows = self._connection.execute(
            "SELECT m.* FROM messages m JOIN turns t ON t.turn_id=m.turn_id WHERE t.conversation_id=? ORDER BY t.turn_number, CASE WHEN m.role='user' THEN 0 ELSE 1 END, m.created_at, m.message_id",
            (conversation_id,),
        ).fetchall()
        return [message for row in rows if (message := self._message(row)) is not None]

    @_database_locked
    def list_turns(self, conversation_id: str) -> list[TurnRecord]:
        rows = self._connection.execute("SELECT * FROM turns WHERE conversation_id=? ORDER BY turn_number", (conversation_id,)).fetchall()
        return [turn for row in rows if (turn := self._turn(row)) is not None]

    @_database_locked
    def list_turn_summaries(self, conversation_id: str) -> list[TurnSummary]:
        rows = self._connection.execute(
            """
            SELECT t.*, m.content AS question
            FROM turns t
            LEFT JOIN messages m ON m.turn_id=t.turn_id AND m.role='user'
            WHERE t.conversation_id=?
            ORDER BY t.turn_number
            """,
            (conversation_id,),
        ).fetchall()
        return [summary for row in rows if (summary := self._turn_summary(row)) is not None]

    @_database_locked
    def list_turns_window(self, conversation_id: str, offset: int, limit: int) -> list[TurnRecord]:
        offset = max(0, offset)
        limit = max(1, limit)
        rows = self._connection.execute(
            "SELECT * FROM turns WHERE conversation_id=? ORDER BY turn_number LIMIT ? OFFSET ?",
            (conversation_id, limit, offset),
        ).fetchall()
        return [turn for row in rows if (turn := self._turn(row)) is not None]

    @_database_locked
    def list_messages_window(self, conversation_id: str, offset: int, limit: int) -> list[Message]:
        offset = max(0, offset)
        limit = max(1, limit)
        rows = self._connection.execute(
            """
            SELECT m.*
            FROM messages m
            JOIN turns t ON t.turn_id=m.turn_id
            WHERE t.conversation_id=? AND t.turn_number>? AND t.turn_number<=?
            ORDER BY t.turn_number, CASE WHEN m.role='user' THEN 0 ELSE 1 END, m.created_at, m.message_id
            """,
            (conversation_id, offset, offset + limit),
        ).fetchall()
        return [message for row in rows if (message := self._message(row)) is not None]

    @_database_locked
    def recent_completed_turns(self, conversation_id: str, max_turns: int, max_chars: int) -> list[RecentTurn]:
        rows = self._connection.execute(
            "SELECT * FROM turns WHERE conversation_id=? AND status='completed' AND public_visibility=1 ORDER BY turn_number DESC LIMIT ?",
            (conversation_id, max_turns),
        ).fetchall()
        selected: list[RecentTurn] = []
        total = 0
        for row in rows:
            user = self.get_user_message(row["turn_id"])
            assistant = self._message(self._connection.execute("SELECT * FROM messages WHERE turn_id=? AND role='assistant'", (row["turn_id"],)).fetchone())
            if user is None or assistant is None:
                continue
            size = len(user.content) + len(assistant.content)
            if selected and total + size > max_chars:
                break
            selected.append(
                RecentTurn(
                    turn_id=row["turn_id"],
                    user_message_id=user.message_id,
                    assistant_message_id=assistant.message_id,
                    user_content=user.content,
                    assistant_content=assistant.content,
                    citations=assistant.citations,
                    resolved_context=(
                        ResolvedTurnContext.model_validate(
                            json.loads(row["resolved_context_json"])
                        )
                        if row["resolved_context_json"]
                        else None
                    ),
                )
            )
            total += size
        selected.reverse()
        return selected

    @_database_locked
    def public_history(self, conversation_id: str) -> list[RecentTurn]:
        """Return the complete ordered public history without an N-turn window."""

        rows = self._connection.execute(
            "SELECT * FROM turns WHERE conversation_id=? AND status='completed' AND public_visibility=1 ORDER BY turn_number",
            (conversation_id,),
        ).fetchall()
        history: list[RecentTurn] = []
        for row in rows:
            user = self.get_user_message(row["turn_id"])
            assistant = self._message(self._connection.execute("SELECT * FROM messages WHERE turn_id=? AND role='assistant'", (row["turn_id"],)).fetchone())
            if user is None or assistant is None:
                continue
            history.append(RecentTurn(
                turn_id=row["turn_id"],
                user_message_id=user.message_id,
                assistant_message_id=assistant.message_id,
                user_content=user.content,
                assistant_content=assistant.content,
                citations=assistant.citations,
                resolved_context=(
                    ResolvedTurnContext.model_validate(
                        json.loads(row["resolved_context_json"])
                    )
                    if row["resolved_context_json"]
                    else None
                ),
            ))
        return history


__all__ = ["SCHEMA", "SQLiteConversationRepository"]

"""Small SQLite repository for durable local research facts."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from functools import wraps
from pathlib import Path
from threading import RLock

from .checkpoint_store import serialize_checkpoint

from ..domain import (
    AnswerBlockRecord,
    Attempt,
    Checkpoint,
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
    TraceEvent,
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
    terminal_attempts_json TEXT NOT NULL DEFAULT '[]',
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
    answer_blocks_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (turn_id, role)
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    source_attempt_id TEXT,
    resume_reason TEXT NOT NULL DEFAULT 'initial',
    protocol_fingerprint TEXT NOT NULL DEFAULT 'unconfigured',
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
        if "terminal_attempts_json" not in columns:
            self._connection.execute(
                "ALTER TABLE turns ADD COLUMN terminal_attempts_json TEXT NOT NULL DEFAULT '[]'"
            )
        message_columns = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "answer_blocks_json" not in message_columns:
            self._connection.execute(
                "ALTER TABLE messages ADD COLUMN answer_blocks_json TEXT NOT NULL DEFAULT '[]'"
            )
        attempt_columns = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(attempts)").fetchall()
        }
        for name, definition in {
            "attempt_number": "INTEGER NOT NULL DEFAULT 1",
            "source_attempt_id": "TEXT",
            "resume_reason": "TEXT NOT NULL DEFAULT 'initial'",
            "protocol_fingerprint": "TEXT NOT NULL DEFAULT 'unconfigured'",
        }.items():
            if name not in attempt_columns:
                self._connection.execute(f"ALTER TABLE attempts ADD COLUMN {name} {definition}")
        self._connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_attempt_turn_number ON attempts(turn_id, attempt_number)"
        )
        self._connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_attempt_source ON attempts(source_attempt_id) WHERE source_attempt_id IS NOT NULL"
        )
        self._connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_attempt_running_turn ON attempts(turn_id) WHERE status='running'"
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
                "INSERT INTO messages(message_id, turn_id, role, content, citations_json, answer_blocks_json, created_at) VALUES (?, ?, 'user', ?, '[]', '[]', ?)",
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
            raw_attempts = json.loads(row["terminal_attempts_json"] or "[]")
            failure = PublicFailure(
                failure_code=row["failure_code"],
                retryable=bool(row["retryable"]),
                public_message=row["public_message"] or "The turn could not be completed.",
                terminal_attempts=raw_attempts,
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

    @staticmethod
    def _attempt(row: sqlite3.Row | None) -> Attempt | None:
        if row is None:
            return None
        return Attempt(
            attempt_id=row["attempt_id"],
            turn_id=row["turn_id"],
            attempt_number=int(row["attempt_number"] or 1),
            source_attempt_id=row["source_attempt_id"],
            resume_reason=row["resume_reason"] or "initial",
            protocol_fingerprint=row["protocol_fingerprint"] or "unconfigured",
            status=row["status"],
            profile_snapshot=json.loads(row["profile_snapshot_json"] or "{}"),
            checkpoint_ref=row["checkpoint_ref"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    @staticmethod
    def _checkpoint(row: sqlite3.Row | None) -> Checkpoint | None:
        if row is None:
            return None
        return Checkpoint(
            checkpoint_id=row["checkpoint_id"],
            attempt_id=row["attempt_id"],
            sequence=int(row["sequence"]),
            schema_version=int(row["schema_version"]),
            revision_fingerprint=row["revision_fingerprint"],
            state=json.loads(row["state_json"]),
            digest=row["digest"],
            created_at=row["created_at"],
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
                "INSERT INTO messages(message_id, turn_id, role, content, citations_json, answer_blocks_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?, ?)",
                (
                    f"msg_{uuid.uuid4().hex[:12]}",
                    turn_id,
                    result.assistant_content,
                    json.dumps([citation.model_dump(mode="json") for citation in result.citations]),
                    json.dumps([block.model_dump(mode="json") for block in result.answer_blocks]),
                    now,
                ),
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
                "UPDATE turns SET status='failed', failure_code=?, retryable=?, public_message=?, terminal_attempts_json=?, progress_events_json=?, finished_at=? WHERE turn_id=?",
                (
                    failure.failure_code,
                    int(failure.retryable),
                    failure.public_message,
                    json.dumps([item.model_dump(mode="json") for item in failure.terminal_attempts], ensure_ascii=False),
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

    @staticmethod
    def _checkpoint_payload(
        payload: Mapping[str, object],
        *,
        attempt_id: str,
        revision_fingerprint: str,
    ) -> dict[str, object]:
        raw = dict(payload)
        if {"schema_version", "attempt_id", "revision_fingerprint", "state", "digest"}.issubset(raw):
            state = raw.get("state")
            if not isinstance(state, Mapping):
                raise ValueError("checkpoint state is invalid")
        else:
            state = raw
        return serialize_checkpoint(
            dict(state),
            attempt_id=attempt_id,
            revision_fingerprint=revision_fingerprint,
        )

    def _insert_checkpoint_tx(
        self,
        attempt_id: str,
        payload: Mapping[str, object],
        *,
        revision_fingerprint: str,
        boundary: str | None = None,
    ) -> Checkpoint:
        normalized = self._checkpoint_payload(
            payload,
            attempt_id=attempt_id,
            revision_fingerprint=revision_fingerprint,
        )
        checkpoint_id = f"checkpoint_{uuid.uuid4().hex[:16]}"
        now = utc_now()
        self._connection.execute("DELETE FROM checkpoints WHERE attempt_id=?", (attempt_id,))
        self._connection.execute(
            "INSERT INTO checkpoints(checkpoint_id, attempt_id, sequence, schema_version, revision_fingerprint, state_json, digest, created_at) VALUES (?, ?, 1, ?, ?, ?, ?, ?)",
            (
                checkpoint_id,
                attempt_id,
                normalized["schema_version"],
                normalized["revision_fingerprint"],
                json.dumps(normalized["state"], ensure_ascii=False, separators=(",", ":")),
                normalized["digest"],
                now,
            ),
        )
        self._connection.execute(
            "UPDATE attempts SET checkpoint_ref=? WHERE attempt_id=?",
            (checkpoint_id, attempt_id),
        )
        checkpoint = Checkpoint(
            checkpoint_id=checkpoint_id,
            attempt_id=attempt_id,
            sequence=1,
            schema_version=int(normalized["schema_version"]),
            revision_fingerprint=str(normalized["revision_fingerprint"]),
            state=dict(normalized["state"]),
            digest=str(normalized["digest"]),
            created_at=now,
        )
        if boundary is not None:
            row = self._connection.execute(
                "SELECT turn_id FROM attempts WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            if row is not None:
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "checkpoint",
                    {
                        "boundary": boundary,
                        "checkpointId": checkpoint.checkpoint_id,
                        "sequence": checkpoint.sequence,
                        "digest": checkpoint.digest,
                        "revisionFingerprint": checkpoint.revision_fingerprint,
                    },
                    created_at=now,
                )
        return checkpoint

    def _insert_public_event_tx(
        self,
        turn_id: str,
        attempt_id: str,
        kind: str,
        payload: Mapping[str, object],
        *,
        created_at: str | None = None,
    ) -> TraceEvent:
        event_id = f"evt_{uuid.uuid4().hex[:16]}"
        now = created_at or utc_now()
        row = self._connection.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM interaction_trace_events WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        seq = int(row[0])
        encoded = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))
        self._connection.execute(
            "INSERT INTO interaction_trace_events(event_id, turn_id, attempt_id, seq, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_id, turn_id, attempt_id, seq, kind, encoded, now),
        )
        return TraceEvent(
            event_id=event_id,
            seq=seq,
            turn_id=turn_id,
            attempt_id=attempt_id,
            kind=kind,
            payload=dict(payload),
            created_at=now,
        )

    @_database_locked
    def begin_turn_with_attempt(
        self,
        conversation_id: str,
        question: str,
        scope_doc_ids: Sequence[str],
        *,
        retry_of_turn_id: str | None = None,
        profile_snapshot: Mapping[str, object] | None = None,
        protocol_fingerprint: str = "unconfigured",
        initial_checkpoint: Mapping[str, object] | None = None,
    ) -> tuple[TurnRecord, Attempt]:
        conversation = self.get_conversation(conversation_id)
        if conversation is None:
            raise KeyError(conversation_id)
        question = question.strip()
        if not question:
            raise ValueError("Question cannot be empty")
        now = utc_now()
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        attempt_id = f"attempt_{turn_id}_001"
        scope = list(dict.fromkeys(scope_doc_ids))
        row = self._connection.execute(
            "SELECT COALESCE(MAX(turn_number), 0) + 1 FROM turns WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        turn_number = int(row[0])
        with self._connection:
            self._connection.execute(
                "INSERT INTO turns (turn_id, conversation_id, turn_number, retry_of_turn_id, status, scope_doc_ids_json, outcome, stop_reason, observed_revisions_json, progress_events_json, failure_code, retryable, public_message, started_at, finished_at) VALUES (?, ?, ?, ?, 'running', ?, NULL, NULL, ?, '[]', NULL, NULL, NULL, ?, NULL)",
                (turn_id, conversation_id, turn_number, retry_of_turn_id, json.dumps(scope), "{}", now),
            )
            self._connection.execute(
                "INSERT INTO messages(message_id, turn_id, role, content, citations_json, answer_blocks_json, created_at) VALUES (?, ?, 'user', ?, '[]', '[]', ?)",
                (f"msg_{uuid.uuid4().hex[:12]}", turn_id, question, now),
            )
            self._connection.execute(
                "INSERT INTO attempts(attempt_id, turn_id, attempt_number, source_attempt_id, resume_reason, protocol_fingerprint, status, profile_snapshot_json, started_at) VALUES (?, ?, 1, NULL, 'initial', ?, 'running', ?, ?)",
                (attempt_id, turn_id, protocol_fingerprint, json.dumps(dict(profile_snapshot or {}), ensure_ascii=False), now),
            )
            self._connection.execute("UPDATE conversations SET updated_at=? WHERE conversation_id=?", (now, conversation_id))
            if initial_checkpoint is not None:
                self._insert_checkpoint_tx(
                    attempt_id,
                    initial_checkpoint,
                    revision_fingerprint=str(initial_checkpoint.get("revision_fingerprint", "unconfigured")),
                    boundary="initial",
                )
        return self.get_turn(turn_id), self.get_attempt(attempt_id)  # type: ignore[return-value]

    @_database_locked
    def create_attempt(
        self,
        attempt_id: str,
        turn_id: str,
        *,
        profile_snapshot: Mapping[str, object] | None = None,
        attempt_number: int | None = None,
        source_attempt_id: str | None = None,
        resume_reason: str = "initial",
        protocol_fingerprint: str = "unconfigured",
    ) -> None:
        if attempt_number is None:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM attempts WHERE turn_id=?",
                (turn_id,),
            ).fetchone()
            attempt_number = int(row[0])
        with self._connection:
            self._connection.execute(
                "INSERT OR IGNORE INTO attempts(attempt_id, turn_id, attempt_number, source_attempt_id, resume_reason, protocol_fingerprint, status, profile_snapshot_json, started_at) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?)",
                (attempt_id, turn_id, attempt_number, source_attempt_id, resume_reason, protocol_fingerprint, json.dumps(dict(profile_snapshot or {}), ensure_ascii=False), utc_now()),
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
            row = self._connection.execute(
                "SELECT turn_id FROM attempts WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            changed = self._connection.execute(
                "UPDATE attempts SET status=?, error_code=?, error_message=?, finished_at=? WHERE attempt_id=?",
                (status, error_code, error_message, finished, attempt_id),
            )
            if row is not None and changed.rowcount == 1:
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "error" if status == "error" else "state",
                    {
                        "status": status,
                        "code": error_code,
                        "message": error_message,
                    },
                )

    @_database_locked
    def get_attempt(self, attempt_id: str) -> Attempt | None:
        return self._attempt(
            self._connection.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        )

    @_database_locked
    def list_attempts(self, turn_id: str) -> list[Attempt]:
        rows = self._connection.execute(
            "SELECT * FROM attempts WHERE turn_id=? ORDER BY attempt_number",
            (turn_id,),
        ).fetchall()
        return [item for row in rows if (item := self._attempt(row)) is not None]

    @_database_locked
    def latest_attempt(self, turn_id: str) -> Attempt | None:
        return self._attempt(
            self._connection.execute(
                "SELECT * FROM attempts WHERE turn_id=? ORDER BY attempt_number DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
        )

    @_database_locked
    def load_latest_checkpoint(self, attempt_id: str) -> Checkpoint | None:
        return self._checkpoint(
            self._connection.execute(
                "SELECT * FROM checkpoints WHERE attempt_id=? ORDER BY sequence DESC LIMIT 1",
                (attempt_id,),
            ).fetchone()
        )

    @_database_locked
    def commit_stable_checkpoint(
        self,
        attempt_id: str,
        checkpoint: Mapping[str, object],
        *,
        revision_fingerprint: str | None = None,
        boundary: str | None = None,
    ) -> Checkpoint:
        with self._connection:
            row = self._connection.execute(
                "SELECT turn_id, status FROM attempts WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            if row is None:
                raise KeyError(attempt_id)
            if row["status"] != "running":
                raise ValueError("attempt is no longer active")
            fingerprint = revision_fingerprint or str(checkpoint.get("revision_fingerprint", "unconfigured"))
            return self._insert_checkpoint_tx(
                attempt_id,
                checkpoint,
                revision_fingerprint=fingerprint,
                boundary=boundary,
            )

    @_database_locked
    def create_recovery_attempt(
        self,
        turn_id: str,
        source_attempt_id: str,
        *,
        profile_snapshot: Mapping[str, object] | None = None,
        protocol_fingerprint: str | None = None,
        resume_reason: str = "error_recovery",
        checkpoint: Mapping[str, object] | None = None,
    ) -> Attempt:
        """Atomically allocate one successor Attempt from a source checkpoint."""

        try:
            self._connection.execute("BEGIN IMMEDIATE")
            source = self._connection.execute(
                "SELECT * FROM attempts WHERE attempt_id=? AND turn_id=?",
                (source_attempt_id, turn_id),
            ).fetchone()
            if source is None:
                raise KeyError(source_attempt_id)
            if source["status"] not in {"paused", "error", "interrupted"}:
                raise ValueError("only a stopped attempt can be recovered")
            running = self._connection.execute(
                "SELECT 1 FROM attempts WHERE turn_id=? AND status='running' LIMIT 1",
                (turn_id,),
            ).fetchone()
            if running is not None:
                raise ValueError("the turn already has an active attempt")
            latest = self._connection.execute(
                "SELECT * FROM checkpoints WHERE attempt_id=? ORDER BY sequence DESC LIMIT 1",
                (source_attempt_id,),
            ).fetchone()
            if latest is None and checkpoint is None:
                raise ValueError("the source attempt has no checkpoint")
            row = self._connection.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM attempts WHERE turn_id=?",
                (turn_id,),
            ).fetchone()
            number = int(row[0])
            attempt_id = f"attempt_{turn_id}_{number:03d}"
            profile = profile_snapshot if profile_snapshot is not None else json.loads(source["profile_snapshot_json"] or "{}")
            fingerprint = protocol_fingerprint or source["protocol_fingerprint"] or "unconfigured"
            now = utc_now()
            self._connection.execute(
                "INSERT INTO attempts(attempt_id, turn_id, attempt_number, source_attempt_id, resume_reason, protocol_fingerprint, status, profile_snapshot_json, started_at) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?)",
                (attempt_id, turn_id, number, source_attempt_id, resume_reason, fingerprint, json.dumps(dict(profile), ensure_ascii=False), now),
            )
            source_checkpoint = checkpoint
            if source_checkpoint is None and latest is not None:
                source_state = json.loads(latest["state_json"])
                if isinstance(source_state, dict):
                    source_state = dict(source_state)
                    source_state["attempt_id"] = attempt_id
                    source_state["source_attempt_id"] = source_attempt_id
                    source_state["recovery_reason"] = resume_reason
                source_checkpoint = source_state
                revision = str(latest["revision_fingerprint"])
            else:
                if isinstance(source_checkpoint, Mapping):
                    source_checkpoint = dict(source_checkpoint)
                    source_checkpoint["attempt_id"] = attempt_id
                    source_checkpoint["source_attempt_id"] = source_attempt_id
                    source_checkpoint["recovery_reason"] = resume_reason
                revision = str(source_checkpoint.get("revision_fingerprint", "unconfigured")) if source_checkpoint else "unconfigured"
            self._insert_checkpoint_tx(
                attempt_id,
                source_checkpoint or {},
                revision_fingerprint=revision,
                boundary="recovery_restored",
            )
            self._connection.execute(
                "UPDATE turns SET status='running', failure_code=NULL, retryable=NULL, public_message=NULL, finished_at=NULL WHERE turn_id=?",
                (turn_id,),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return self.get_attempt(attempt_id)  # type: ignore[return-value]

    @_database_locked
    def pause_attempt(self, attempt_id: str) -> Attempt:
        with self._connection:
            row = self._connection.execute(
                "SELECT turn_id FROM attempts WHERE attempt_id=? AND status='running'",
                (attempt_id,),
            ).fetchone()
            if row is None:
                current = self.get_attempt(attempt_id)
                if current is None:
                    raise KeyError(attempt_id)
                return current
            self._connection.execute(
                "UPDATE attempts SET status='paused', finished_at=? WHERE attempt_id=? AND status='running'",
                (utc_now(), attempt_id),
            )
            self._connection.execute(
                "UPDATE turns SET status='paused' WHERE turn_id=? AND status='running'",
                (row["turn_id"],),
            )
            self._insert_public_event_tx(
                row["turn_id"],
                attempt_id,
                "paused",
                {"status": "paused", "message": "研究已停止，可以继续或重写。"},
            )
        return self.get_attempt(attempt_id)  # type: ignore[return-value]

    @_database_locked
    def finish_attempt(
        self,
        attempt_id: str,
        status: str,
        *,
        result: TurnResult | None = None,
        failure: PublicFailure | None = None,
        progress_events: Sequence[ProgressRecord] = (),
        checkpoint: Mapping[str, object] | None = None,
    ) -> Attempt:
        if status not in {"completed", "error", "interrupted", "paused"}:
            raise ValueError("invalid attempt terminal status")
        now = utc_now()
        with self._connection:
            row = self._connection.execute("SELECT turn_id, status FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if row is None:
                raise KeyError(attempt_id)
            if row["status"] != "running":
                return self.get_attempt(attempt_id)  # type: ignore[return-value]
            changed = self._connection.execute(
                "UPDATE attempts SET status=?, error_code=?, error_message=?, finished_at=? WHERE attempt_id=? AND status='running'",
                (status, failure.failure_code if failure else None, failure.public_message if failure else None, now, attempt_id),
            )
            if changed.rowcount != 1:
                return self.get_attempt(attempt_id)  # type: ignore[return-value]
            if checkpoint is not None:
                self._insert_checkpoint_tx(
                    attempt_id,
                    checkpoint,
                    revision_fingerprint=str(checkpoint.get("revision_fingerprint", "unconfigured")),
                    boundary=f"finish_{status}",
                )
            if progress_events:
                self._connection.execute(
                    "UPDATE turns SET progress_events_json=? WHERE turn_id=?",
                    (json.dumps([item.model_dump(mode="json") for item in progress_events], ensure_ascii=False), row["turn_id"]),
                )
            if result is not None:
                self._connection.execute(
                    "UPDATE turns SET status='completed', outcome=?, research_status=?, stop_reason=?, observed_revisions_json=?, finished_at=? WHERE turn_id=?",
                    (result.outcome, result.research_status, result.stop_reason, json.dumps(result.observed_revisions), now, row["turn_id"]),
                )
                self._connection.execute(
                    "INSERT OR REPLACE INTO messages(message_id, turn_id, role, content, citations_json, answer_blocks_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?, ?)",
                    (
                        f"msg_{uuid.uuid4().hex[:12]}",
                        row["turn_id"],
                        result.assistant_content,
                        json.dumps([item.model_dump(mode="json") for item in result.citations]),
                        json.dumps([block.model_dump(mode="json") for block in result.answer_blocks]),
                        now,
                    ),
                )
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "answer",
                    {
                        "outcome": result.outcome,
                        "researchStatus": result.research_status,
                        "content": result.assistant_content,
                        "citations": [item.model_dump(mode="json") for item in result.citations],
                        "answerBlocks": [item.model_dump(mode="json") for item in result.answer_blocks],
                        "limitations": result.limitations,
                    },
                    created_at=now,
                )
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "complete",
                    {"status": "completed", "outcome": result.outcome},
                    created_at=now,
                )
            elif failure is not None:
                self._connection.execute(
                    "UPDATE turns SET status='failed', failure_code=?, retryable=?, public_message=?, terminal_attempts_json=?, finished_at=? WHERE turn_id=?",
                    (
                        failure.failure_code,
                        int(failure.retryable),
                        failure.public_message,
                        json.dumps([item.model_dump(mode="json") for item in failure.terminal_attempts], ensure_ascii=False),
                        now,
                        row["turn_id"],
                    ),
                )
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "error",
                    {
                        "code": failure.failure_code,
                        "message": failure.public_message,
                        "retryable": failure.retryable,
                        "terminalAttempts": [item.model_dump(mode="json") for item in failure.terminal_attempts],
                    },
                    created_at=now,
                )
            elif status == "completed":
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "complete",
                    {"status": "completed"},
                    created_at=now,
                )
            else:
                self._insert_public_event_tx(
                    row["turn_id"],
                    attempt_id,
                    "state",
                    {"status": status},
                    created_at=now,
                )
        return self.get_attempt(attempt_id)  # type: ignore[return-value]

    @_database_locked
    def mark_running_interrupted(self) -> int:
        now = utc_now()
        with self._connection:
            running_attempts = self._connection.execute(
                "SELECT attempt_id, turn_id FROM attempts WHERE status='running'"
            ).fetchall()
            attempt_result = self._connection.execute(
                "UPDATE attempts SET status='interrupted', error_code='internal_error', error_message='The previous run was interrupted.', finished_at=? WHERE status='running'",
                (now,),
            )
            turn_result = self._connection.execute(
                "UPDATE turns SET status='interrupted', failure_code='internal_error', retryable=1, public_message='The previous run was interrupted.', finished_at=? WHERE status='running'",
                (now,),
            )
            for item in running_attempts:
                self._insert_public_event_tx(
                    item["turn_id"],
                    item["attempt_id"],
                    "error",
                    {"code": "internal_error", "message": "The previous run was interrupted.", "retryable": True},
                    created_at=now,
                )
        return attempt_result.rowcount or turn_result.rowcount

    def mark_running_attempts_interrupted(self) -> int:
        return self.mark_running_interrupted()

    @_database_locked
    def append_public_event(
        self,
        turn_id: str,
        attempt_id: str,
        kind: str,
        payload: Mapping[str, object],
    ) -> TraceEvent:
        with self._connection:
            return self._insert_public_event_tx(turn_id, attempt_id, kind, payload)

    @_database_locked
    def list_turn_events(self, turn_id: str, *, kind: str | None = None) -> list[TraceEvent]:
        query = "SELECT * FROM interaction_trace_events WHERE turn_id=?"
        args: list[object] = [turn_id]
        if kind:
            query += " AND kind=?"
            args.append(kind)
        query += " ORDER BY rowid"
        rows = self._connection.execute(query, args).fetchall()
        return [
            TraceEvent(
                event_id=row["event_id"],
                seq=int(row["seq"]),
                turn_id=row["turn_id"],
                attempt_id=row["attempt_id"],
                kind=row["kind"],
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def _message(self, row: sqlite3.Row | None) -> Message | None:
        if row is None:
            return None
        return Message(
            message_id=row["message_id"],
            turn_id=row["turn_id"],
            role=row["role"],
            content=row["content"],
            citations=[CitationSnapshot.model_validate(item) for item in json.loads(row["citations_json"] or "[]")],
            answer_blocks=[AnswerBlockRecord.model_validate(item) for item in json.loads(row["answer_blocks_json"] or "[]")],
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

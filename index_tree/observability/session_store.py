"""SQLite-backed, best-effort event storage for local backend debugging."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Any, Iterator, Mapping
from uuid import uuid4


logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _header_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    return candidate if _ID_RE.fullmatch(candidate) else None


def _json_payload(payload: Mapping[str, Any] | None) -> str:
    if payload is None:
        return "{}"
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )


@dataclass(frozen=True, slots=True)
class RequestTrace:
    """Identifiers that connect one HTTP request to a conversation and turn."""

    session_id: str
    request_id: str
    turn_id: str | None = None

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> "RequestTrace":
        session_id = _header_id(headers.get("X-PageIndex-Session-ID"))
        request_id = _header_id(headers.get("X-PageIndex-Request-ID"))
        turn_id = _header_id(headers.get("X-PageIndex-Turn-ID"))
        return cls(
            session_id=session_id or _new_id("sess"),
            request_id=request_id or _new_id("req"),
            turn_id=turn_id,
        )

    def as_dict(self) -> dict[str, str]:
        values = {
            "session_id": self.session_id,
            "request_id": self.request_id,
        }
        if self.turn_id is not None:
            values["turn_id"] = self.turn_id
        return values


_active_store: ContextVar["SessionStore | None"] = ContextVar(
    "pageindex_active_session_store", default=None
)
_active_trace: ContextVar[RequestTrace | None] = ContextVar(
    "pageindex_active_request_trace", default=None
)


@contextmanager
def bind_session_trace(
    store: "SessionStore", trace: RequestTrace
) -> Iterator[None]:
    store_token: Token[SessionStore | None] = _active_store.set(store)
    trace_token: Token[RequestTrace | None] = _active_trace.set(trace)
    try:
        yield
    finally:
        _active_trace.reset(trace_token)
        _active_store.reset(store_token)


def current_trace() -> RequestTrace | None:
    return _active_trace.get()


def record_current_event(
    event_type: str,
    *,
    payload: Mapping[str, Any] | None = None,
    duration_ms: float | None = None,
    status_code: int | None = None,
    error_code: str | None = None,
    error_type: str | None = None,
) -> bool:
    """Record an event for the current request when one is bound."""

    store = _active_store.get()
    trace = _active_trace.get()
    if store is None or trace is None:
        return False
    return store.record_event(
        trace,
        event_type,
        payload=payload,
        duration_ms=duration_ms,
        status_code=status_code,
        error_code=error_code,
        error_type=error_type,
    )


class SessionStore:
    """Persist raw request and internal events in one local SQLite database.

    The store opens short-lived connections so it is safe to use from FastAPI
    worker threads and does not retain a connection across a reload or fork.
    Observability is deliberately best effort: a database failure is logged and
    never allowed to change the backend response. Payloads are intentionally
    stored without redaction for this personal local-debugging workflow.
    """

    def __init__(self, path: str | Path) -> None:
        if not isinstance(path, (str, Path)):
            raise TypeError("session store path must be a string or Path")
        if isinstance(path, str) and not path.strip():
            raise ValueError("session store path must be non-empty")
        self.path = Path(path).expanduser() if path != ":memory:" else Path(path)
        self._database = str(path)
        self._lock = RLock()
        self._closed = False
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        if self._database != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._database, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._lock:
            try:
                with self._connect() as connection:
                    if self._database != ":memory:":
                        connection.execute("PRAGMA journal_mode = WAL")
                    connection.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            session_id TEXT PRIMARY KEY,
                            first_seen_at TEXT NOT NULL,
                            last_seen_at TEXT NOT NULL,
                            status TEXT NOT NULL,
                            request_count INTEGER NOT NULL DEFAULT 0,
                            error_count INTEGER NOT NULL DEFAULT 0
                        );

                        CREATE TABLE IF NOT EXISTS events (
                            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id TEXT NOT NULL,
                            request_id TEXT NOT NULL,
                            turn_id TEXT,
                            occurred_at TEXT NOT NULL,
                            event_type TEXT NOT NULL,
                            method TEXT,
                            path TEXT,
                            status_code INTEGER,
                            duration_ms REAL,
                            error_code TEXT,
                            error_type TEXT,
                            payload_json TEXT NOT NULL,
                            FOREIGN KEY (session_id) REFERENCES sessions(session_id)
                                ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_events_session_time
                            ON events (session_id, event_id);
                        CREATE INDEX IF NOT EXISTS idx_events_request
                            ON events (request_id, event_id);
                        CREATE INDEX IF NOT EXISTS idx_sessions_last_seen
                            ON sessions (last_seen_at DESC);
                        """
                    )
            except (OSError, sqlite3.Error):
                logger.exception("Unable to initialize session store at %s", self.path)

    @staticmethod
    def _decode_event(row: sqlite3.Row) -> dict[str, Any]:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError):
            payload = {}
        return {
            "event_id": row["event_id"],
            "session_id": row["session_id"],
            "request_id": row["request_id"],
            "turn_id": row["turn_id"],
            "occurred_at": row["occurred_at"],
            "event_type": row["event_type"],
            "method": row["method"],
            "path": row["path"],
            "status_code": row["status_code"],
            "duration_ms": row["duration_ms"],
            "error_code": row["error_code"],
            "error_type": row["error_type"],
            "payload": payload,
        }

    def record_event(
        self,
        trace: RequestTrace,
        event_type: str,
        *,
        method: str | None = None,
        path: str | None = None,
        payload: Mapping[str, Any] | None = None,
        occurred_at: str | None = None,
        duration_ms: float | None = None,
        status_code: int | None = None,
        error_code: str | None = None,
        error_type: str | None = None,
    ) -> bool:
        if self._closed:
            return False
        if not isinstance(trace, RequestTrace):
            raise TypeError("trace must be a RequestTrace")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")
        timestamp = occurred_at or _utc_now()
        event_name = event_type.strip()
        error_event = event_name.endswith(".failed") or (
            status_code is not None and status_code >= 400
        )
        with self._lock:
            try:
                with self._connect() as connection:
                    connection.execute(
                        """
                        INSERT INTO sessions (
                            session_id, first_seen_at, last_seen_at, status
                        ) VALUES (?, ?, ?, ?)
                        ON CONFLICT(session_id) DO UPDATE SET last_seen_at = excluded.last_seen_at
                        """,
                        (trace.session_id, timestamp, timestamp, "running"),
                    )
                    connection.execute(
                        """
                        INSERT INTO events (
                            session_id, request_id, turn_id, occurred_at, event_type,
                            method, path, status_code, duration_ms, error_code,
                            error_type, payload_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trace.session_id,
                            trace.request_id,
                            trace.turn_id,
                            timestamp,
                            event_name,
                            method,
                            path,
                            status_code,
                            duration_ms,
                            error_code,
                            error_type,
                            _json_payload(payload),
                        ),
                    )
                    if event_name == "request.started":
                        connection.execute(
                            """
                            UPDATE sessions
                            SET request_count = request_count + 1, status = 'running'
                            WHERE session_id = ?
                            """,
                            (trace.session_id,),
                        )
                    elif error_event:
                        connection.execute(
                            """
                            UPDATE sessions
                            SET error_count = error_count + 1, status = 'error'
                            WHERE session_id = ?
                            """,
                            (trace.session_id,),
                        )
                    elif event_name == "request.completed":
                        connection.execute(
                            "UPDATE sessions SET status = 'completed' WHERE session_id = ?",
                            (trace.session_id,),
                        )
                return True
            except (OSError, sqlite3.Error):
                logger.exception("Unable to record session event at %s", self.path)
                return False

    def list_sessions(self, *, limit: int = _DEFAULT_LIMIT) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")
        if not 1 <= limit <= _MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_LIMIT}")
        if self._closed:
            return []
        with self._lock:
            try:
                with self._connect() as connection:
                    rows = connection.execute(
                        """
                        SELECT session_id, first_seen_at, last_seen_at, status,
                               request_count, error_count
                        FROM sessions
                        ORDER BY last_seen_at DESC, session_id DESC
                        LIMIT ?
                        """,
                        (limit,),
                    ).fetchall()
                return [dict(row) for row in rows]
            except (OSError, sqlite3.Error):
                logger.exception("Unable to list sessions from %s", self.path)
                return []

    def get_session(
        self, session_id: str, *, event_limit: int = 500
    ) -> dict[str, Any] | None:
        if not isinstance(session_id, str) or not _ID_RE.fullmatch(session_id):
            return None
        if isinstance(event_limit, bool) or not isinstance(event_limit, int):
            raise TypeError("event_limit must be an integer")
        if not 1 <= event_limit <= 2_000:
            raise ValueError("event_limit must be between 1 and 2000")
        if self._closed:
            return None
        with self._lock:
            try:
                with self._connect() as connection:
                    session = connection.execute(
                        """
                        SELECT session_id, first_seen_at, last_seen_at, status,
                               request_count, error_count
                        FROM sessions WHERE session_id = ?
                        """,
                        (session_id,),
                    ).fetchone()
                    if session is None:
                        return None
                    events = connection.execute(
                        """
                        SELECT event_id, session_id, request_id, turn_id,
                               occurred_at, event_type, method, path, status_code,
                               duration_ms, error_code, error_type, payload_json
                        FROM events
                        WHERE session_id = ?
                        ORDER BY event_id ASC
                        LIMIT ?
                        """,
                        (session_id, event_limit),
                    ).fetchall()
                return {
                    "session": dict(session),
                    "events": [self._decode_event(row) for row in events],
                }
            except (OSError, sqlite3.Error):
                logger.exception("Unable to read session %s from %s", session_id, self.path)
                return None

    def close(self) -> None:
        self._closed = True


__all__ = [
    "RequestTrace",
    "SessionStore",
    "bind_session_trace",
    "current_trace",
    "record_current_event",
]

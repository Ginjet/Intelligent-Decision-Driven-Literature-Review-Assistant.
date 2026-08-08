"""Durable public progress events and a small SSE fan-out broker."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any, AsyncIterator, Mapping
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EventStore:
    """SQLite-backed event log with bounded replay and in-process subscribers."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.executescript(
            """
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
            CREATE INDEX IF NOT EXISTS idx_sse_events_attempt_seq
                ON sse_events(attempt_id, seq);
            CREATE TABLE IF NOT EXISTS command_receipts (
                command_id TEXT PRIMARY KEY,
                command_name TEXT NOT NULL,
                target_id TEXT NOT NULL,
                response_json TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS interaction_trace_events (
                event_id TEXT PRIMARY KEY,
                turn_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (attempt_id, seq)
            );
            """
        )
        self._connection.commit()
        self._subscribers: dict[
            str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]]
        ] = defaultdict(list)
        self._inflight_commands: set[str] = set()
        self._published_event_ids: set[str] = set()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def append(
        self,
        attempt_id: str,
        turn_id: str,
        event_name: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM interaction_trace_events WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            seq = int(row["next_seq"])
            event = {
                "id": f"evt_{uuid.uuid4().hex[:16]}",
                "event": event_name,
                "turnId": turn_id,
                "attemptId": attempt_id,
                "seq": seq,
                "createdAt": _now(),
                "data": data,
            }
            encoded = json.dumps(data, ensure_ascii=False)
            self._connection.execute(
                "INSERT INTO sse_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    attempt_id,
                    turn_id,
                    seq,
                    event_name,
                    event["createdAt"],
                    encoded,
                ),
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO interaction_trace_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    turn_id,
                    attempt_id,
                    seq,
                    event_name,
                    encoded,
                    event["createdAt"],
                ),
            )
            self._connection.execute(
                "DELETE FROM sse_events WHERE attempt_id=? AND seq <= ?",
                (attempt_id, max(0, seq - 4999)),
            )
        self.publish_committed(event)
        return event

    def publish_committed(self, event: Mapping[str, Any]) -> None:
        """Broadcast an event that was committed by the canonical repository."""

        normalized = dict(event)
        event_id = str(normalized.get("id", ""))
        attempt_id = str(normalized.get("attemptId", ""))
        if not event_id or not attempt_id:
            return
        with self._lock:
            if event_id in self._published_event_ids:
                return
            self._published_event_ids.add(event_id)
            subscribers = list(self._subscribers.get(attempt_id, ()))
        for loop, queue in subscribers:
            loop.call_soon_threadsafe(queue.put_nowait, normalized)

    def replay(self, attempt_id: str, *, after_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM interaction_trace_events WHERE attempt_id=? AND seq>? ORDER BY seq",
                (attempt_id, after_seq),
            ).fetchall()
        return [
            {
                "id": row["event_id"],
                "event": row["kind"],
                "turnId": row["turn_id"],
                "attemptId": row["attempt_id"],
                "seq": row["seq"],
                "createdAt": row["created_at"],
                "data": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def replay_turn(self, turn_id: str, *, kind: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM interaction_trace_events WHERE turn_id=?"
        args: list[object] = [turn_id]
        if kind:
            query += " AND kind=?"
            args.append(kind)
        query += " ORDER BY rowid"
        with self._lock:
            rows = self._connection.execute(query, args).fetchall()
        return [
            {
                "id": row["event_id"],
                "event": row["kind"],
                "turnId": row["turn_id"],
                "attemptId": row["attempt_id"],
                "seq": row["seq"],
                "createdAt": row["created_at"],
                "data": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def _terminal_consumed(self, attempt_id: str, after_seq: int) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT seq, kind FROM interaction_trace_events WHERE attempt_id=? ORDER BY seq DESC LIMIT 1",
                (attempt_id,),
            ).fetchone()
        return bool(
            row is not None
            and int(row["seq"]) <= after_seq
            and row["kind"] in {"complete", "error", "paused"}
        )

    def command_result(self, command_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT response_json FROM command_receipts WHERE command_id=?",
                (command_id,),
            ).fetchone()
        return json.loads(row["response_json"]) if row and row["response_json"] else None

    def reserve_command(self, command_id: str, command_name: str, target_id: str) -> bool:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT response_json FROM command_receipts WHERE command_id=?",
                (command_id,),
            ).fetchone()
            if row is not None and row["response_json"] is not None:
                return False
            if command_id in self._inflight_commands:
                return False
            if row is None:
                self._connection.execute(
                    "INSERT INTO command_receipts(command_id, command_name, target_id, response_json, created_at) VALUES (?, ?, ?, NULL, ?)",
                    (command_id, command_name, target_id, _now()),
                )
            else:
                self._connection.execute(
                    "UPDATE command_receipts SET command_name=?, target_id=?, created_at=? WHERE command_id=?",
                    (command_name, target_id, _now(), command_id),
                )
            self._inflight_commands.add(command_id)
            return True

    def save_command_result(self, command_id: str, response: dict[str, Any]) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE command_receipts SET response_json=? WHERE command_id=?",
                (json.dumps(response, ensure_ascii=False), command_id),
            )
            self._inflight_commands.discard(command_id)

    def release_command(self, command_id: str) -> None:
        with self._lock:
            self._inflight_commands.discard(command_id)

    async def stream(
        self,
        attempt_id: str,
        *,
        after_seq: int = 0,
    ) -> AsyncIterator[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        with self._lock:
            self._subscribers[attempt_id].append((loop, queue))
        try:
            for event in self.replay(attempt_id, after_seq=after_seq):
                after_seq = int(event["seq"])
                yield event
                if event.get("event") in {"complete", "error", "paused"}:
                    return
            if self._terminal_consumed(attempt_id, after_seq):
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield {"comment": "keep-alive"}
                    continue
                if int(event.get("seq", 0)) <= after_seq:
                    continue
                after_seq = int(event["seq"])
                yield event
                if event.get("event") in {"complete", "error", "paused"}:
                    return
        finally:
            with self._lock:
                items = self._subscribers.get(attempt_id, [])
                self._subscribers[attempt_id] = [
                    item for item in items if item != (loop, queue)
                ]
                if not self._subscribers[attempt_id]:
                    self._subscribers.pop(attempt_id, None)


__all__ = ["EventStore"]

from __future__ import annotations

import math
import os
import sqlite3
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


SQLITE_BM25_SCHEMA_VERSION = 1
_COLLECTIONS = ("document", "node")


def incremental_bm25_fingerprint(*, k1: float, b: float) -> str:
    return (
        f"sqlite-bm25={SQLITE_BM25_SCHEMA_VERSION};method=lucene;"
        f"k1={float(k1)};b={float(b)}"
    )


class IncrementalBM25Error(RuntimeError):
    """Raised when an incremental BM25 database is invalid or unavailable."""


@dataclass(frozen=True, slots=True)
class IncrementalBM25Record:
    identity_key: str
    sort_key: str
    doc_id: str
    document_revision: str
    node_id: str | None
    tokens: tuple[str, ...]

    @classmethod
    def create(
        cls,
        *,
        identity_key: str,
        sort_key: str,
        doc_id: str,
        document_revision: str,
        node_id: str | None,
        tokens: Iterable[str],
    ) -> "IncrementalBM25Record":
        return cls(
            identity_key=identity_key,
            sort_key=sort_key,
            doc_id=doc_id,
            document_revision=document_revision,
            node_id=node_id,
            tokens=tuple(token for token in tokens if isinstance(token, str) and token),
        )


@dataclass(frozen=True, slots=True)
class IncrementalBM25Hit:
    row_id: int
    score: float


class IncrementalBM25Collection:
    """Collection-scoped view used by WorkspaceSearchIndex."""

    def __init__(self, store: "IncrementalBM25", collection: str):
        self.store = store
        self.collection = store.validate_collection(collection)

    @property
    def fingerprint(self) -> str:
        return self.store.fingerprint

    @property
    def _corpus_size(self) -> int:
        return self.store.collection_stats(self.collection)["record_count"]

    def search(
        self,
        query_tokens: list[str],
        top_k: int,
    ) -> list[IncrementalBM25Hit]:
        return self.store.search(self.collection, query_tokens, top_k)


class IncrementalBM25:
    """Persistent Lucene-style BM25 with document-level incremental updates."""

    def __init__(
        self,
        path: str | Path | None,
        *,
        k1: float,
        b: float,
        create: bool = True,
        read_only: bool = False,
    ):
        self.path = Path(path) if path is not None else None
        self.k1 = float(k1)
        self.b = float(b)
        self.read_only = bool(read_only)
        if self.read_only and create:
            raise ValueError("read-only BM25 connections cannot create an index")
        if self.k1 < 0:
            raise ValueError("k1 must be non-negative")
        if not 0 <= self.b <= 1:
            raise ValueError("b must be between 0 and 1")
        if self.path is not None:
            if not create and not self.path.is_file():
                raise FileNotFoundError(str(self.path))
            if not self.read_only:
                self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.read_only and self.path is None:
                raise ValueError("read-only BM25 connections require a file path")
            if self.read_only:
                uri = f"{self.path.resolve().as_uri()}?mode=ro"
                self._connection = sqlite3.connect(
                    uri,
                    uri=True,
                    check_same_thread=False,
                )
            else:
                self._connection = sqlite3.connect(
                    str(self.path) if self.path is not None else ":memory:",
                    # Runtime preflight runs in the application's event-loop
                    # thread while synchronous HTTP mutations run in a worker.
                    # Workspace-level locks serialize access to this connection.
                    check_same_thread=False,
                )
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            if create:
                self._initialize_schema()
            self._validate_metadata(create=create)
        except Exception:
            connection = getattr(self, "_connection", None)
            if connection is not None:
                connection.close()
            raise

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        k1: float,
        b: float,
        read_only: bool = False,
    ) -> "IncrementalBM25":
        return cls(path, k1=k1, b=b, create=False, read_only=read_only)

    @property
    def fingerprint(self) -> str:
        return incremental_bm25_fingerprint(k1=self.k1, b=self.b)

    @staticmethod
    def validate_collection(collection: str) -> str:
        if collection not in _COLLECTIONS:
            raise ValueError(f"collection must be one of {_COLLECTIONS}")
        return collection

    def collection(self, collection: str) -> IncrementalBM25Collection:
        return IncrementalBM25Collection(self, collection)

    def close(self) -> None:
        self._connection.close()

    def _initialize_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS collection_stats (
                collection TEXT PRIMARY KEY,
                record_count INTEGER NOT NULL CHECK(record_count >= 0),
                total_length INTEGER NOT NULL CHECK(total_length >= 0)
            );
            CREATE TABLE IF NOT EXISTS records (
                record_id INTEGER PRIMARY KEY AUTOINCREMENT,
                collection TEXT NOT NULL,
                identity_key TEXT NOT NULL,
                sort_key TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                document_revision TEXT NOT NULL,
                node_id TEXT,
                record_length INTEGER NOT NULL CHECK(record_length >= 0),
                UNIQUE(collection, identity_key)
            );
            CREATE INDEX IF NOT EXISTS records_collection_doc
                ON records(collection, doc_id);
            CREATE TABLE IF NOT EXISTS postings (
                collection TEXT NOT NULL,
                term TEXT NOT NULL,
                record_id INTEGER NOT NULL,
                term_frequency INTEGER NOT NULL CHECK(term_frequency > 0),
                PRIMARY KEY(collection, term, record_id),
                FOREIGN KEY(record_id) REFERENCES records(record_id)
                    ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS postings_record
                ON postings(record_id);
            CREATE TABLE IF NOT EXISTS term_stats (
                collection TEXT NOT NULL,
                term TEXT NOT NULL,
                document_frequency INTEGER NOT NULL
                    CHECK(document_frequency > 0),
                PRIMARY KEY(collection, term)
            );
            """
        )
        with self._connection:
            for collection in _COLLECTIONS:
                self._connection.execute(
                    """
                    INSERT OR IGNORE INTO collection_stats(
                        collection, record_count, total_length
                    ) VALUES (?, 0, 0)
                    """,
                    (collection,),
                )

    def _metadata(self) -> dict[str, str]:
        return {
            row["key"]: row["value"]
            for row in self._connection.execute("SELECT key, value FROM metadata")
        }

    def _validate_metadata(self, *, create: bool) -> None:
        expected = {
            "schema_version": str(SQLITE_BM25_SCHEMA_VERSION),
            "method": "lucene",
            "k1": repr(self.k1),
            "b": repr(self.b),
        }
        actual = self._metadata()
        if not actual:
            if not create:
                raise IncrementalBM25Error("incremental BM25 metadata is missing")
            with self._connection:
                self._connection.executemany(
                    "INSERT INTO metadata(key, value) VALUES (?, ?)",
                    sorted(expected.items()),
                )
            return
        for key, value in expected.items():
            if actual.get(key) != value:
                raise IncrementalBM25Error(
                    f"incremental BM25 metadata mismatch for {key}"
                )

    def corpus_fingerprint(self) -> str | None:
        row = self._connection.execute(
            "SELECT value FROM metadata WHERE key = 'corpus_fingerprint'"
        ).fetchone()
        return None if row is None else str(row["value"])

    @staticmethod
    def _set_corpus_fingerprint(cursor, fingerprint: str | None) -> None:
        if fingerprint is None:
            cursor.execute("DELETE FROM metadata WHERE key = 'corpus_fingerprint'")
        else:
            cursor.execute(
                """
                INSERT INTO metadata(key, value)
                VALUES ('corpus_fingerprint', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (fingerprint,),
            )

    def collection_stats(self, collection: str) -> dict[str, int | float]:
        collection = self.validate_collection(collection)
        row = self._connection.execute(
            """
            SELECT record_count, total_length
            FROM collection_stats
            WHERE collection = ?
            """,
            (collection,),
        ).fetchone()
        record_count = int(row["record_count"])
        total_length = int(row["total_length"])
        return {
            "record_count": record_count,
            "total_length": total_length,
            "average_length": (total_length / record_count if record_count else 0.0),
        }

    def term_stats(self, collection: str) -> dict[str, int]:
        collection = self.validate_collection(collection)
        return {
            str(row["term"]): int(row["document_frequency"])
            for row in self._connection.execute(
                """
                SELECT term, document_frequency
                FROM term_stats
                WHERE collection = ?
                ORDER BY term
                """,
                (collection,),
            )
        }

    def record_identities(self, collection: str) -> dict[int, str]:
        collection = self.validate_collection(collection)
        return {
            int(row["record_id"]): str(row["identity_key"])
            for row in self._connection.execute(
                """
                SELECT record_id, identity_key
                FROM records
                WHERE collection = ?
                ORDER BY record_id
                """,
                (collection,),
            )
        }

    @staticmethod
    def _insert_records(cursor, collection: str, records) -> int:
        count = 0
        total_length = 0
        term_document_counts: Counter[str] = Counter()
        for record in sorted(records, key=lambda item: item.identity_key):
            frequencies = Counter(record.tokens)
            length = sum(frequencies.values())
            cursor.execute(
                """
                INSERT INTO records(
                    collection, identity_key, sort_key, doc_id,
                    document_revision, node_id, record_length
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    collection,
                    record.identity_key,
                    record.sort_key,
                    record.doc_id,
                    record.document_revision,
                    record.node_id,
                    length,
                ),
            )
            record_id = int(cursor.lastrowid)
            if frequencies:
                cursor.executemany(
                    """
                    INSERT INTO postings(
                        collection, term, record_id, term_frequency
                    ) VALUES (?, ?, ?, ?)
                    """,
                    [
                        (collection, term, record_id, frequency)
                        for term, frequency in sorted(frequencies.items())
                    ],
                )
                term_document_counts.update(frequencies.keys())
            count += 1
            total_length += length
        if term_document_counts:
            cursor.executemany(
                """
                INSERT INTO term_stats(collection, term, document_frequency)
                VALUES (?, ?, ?)
                ON CONFLICT(collection, term) DO UPDATE SET
                    document_frequency = document_frequency + excluded.document_frequency
                """,
                [
                    (collection, term, frequency)
                    for term, frequency in sorted(term_document_counts.items())
                ],
            )
        if count:
            cursor.execute(
                """
                UPDATE collection_stats
                SET record_count = record_count + ?,
                    total_length = total_length + ?
                WHERE collection = ?
                """,
                (count, total_length, collection),
            )
        return count

    @staticmethod
    def _delete_document(cursor, doc_id: str) -> int:
        rows = cursor.execute(
            """
            SELECT collection, record_id, record_length
            FROM records
            WHERE doc_id = ?
            """,
            (doc_id,),
        ).fetchall()
        if not rows:
            return 0
        record_ids = [int(row["record_id"]) for row in rows]
        placeholders = ",".join("?" for _ in record_ids)
        term_counts = cursor.execute(
            f"""
            SELECT collection, term, COUNT(*) AS removed_records
            FROM postings
            WHERE record_id IN ({placeholders})
            GROUP BY collection, term
            """,
            record_ids,
        ).fetchall()
        collection_counts: Counter[str] = Counter()
        collection_lengths: Counter[str] = Counter()
        for row in rows:
            collection = str(row["collection"])
            collection_counts[collection] += 1
            collection_lengths[collection] += int(row["record_length"])
        cursor.execute(
            f"DELETE FROM records WHERE record_id IN ({placeholders})",
            record_ids,
        )
        for row in term_counts:
            removed_records = int(row["removed_records"])
            collection = str(row["collection"])
            term = str(row["term"])
            cursor.execute(
                """
                DELETE FROM term_stats
                WHERE collection = ? AND term = ?
                  AND document_frequency <= ?
                """,
                (collection, term, removed_records),
            )
            cursor.execute(
                """
                UPDATE term_stats
                SET document_frequency = document_frequency - ?
                WHERE collection = ? AND term = ?
                """,
                (removed_records, collection, term),
            )
        for collection, count in collection_counts.items():
            cursor.execute(
                """
                UPDATE collection_stats
                SET record_count = record_count - ?,
                    total_length = total_length - ?
                WHERE collection = ?
                """,
                (count, collection_lengths[collection], collection),
            )
        return len(rows)

    def build(
        self,
        records_by_collection: Mapping[str, Iterable[IncrementalBM25Record]],
        *,
        corpus_fingerprint: str | None = None,
    ) -> None:
        normalized = {
            collection: tuple(records_by_collection.get(collection, ()))
            for collection in _COLLECTIONS
        }
        unknown = set(records_by_collection) - set(_COLLECTIONS)
        if unknown:
            raise ValueError(f"unknown collections: {sorted(unknown)}")
        with self._connection:
            cursor = self._connection.cursor()
            cursor.execute("DELETE FROM records")
            cursor.execute("DELETE FROM term_stats")
            cursor.execute(
                "UPDATE collection_stats SET record_count = 0, total_length = 0"
            )
            cursor.execute("DELETE FROM sqlite_sequence WHERE name = 'records'")
            for collection in _COLLECTIONS:
                self._insert_records(cursor, collection, normalized[collection])
            self._set_corpus_fingerprint(cursor, corpus_fingerprint)
        self.validate(corpus_fingerprint=corpus_fingerprint)

    def add_records(
        self,
        collection: str,
        records: Iterable[IncrementalBM25Record],
        *,
        corpus_fingerprint: str | None = None,
    ) -> int:
        collection = self.validate_collection(collection)
        records = tuple(records)
        with self._connection:
            cursor = self._connection.cursor()
            count = self._insert_records(cursor, collection, records)
            if corpus_fingerprint is not None:
                self._set_corpus_fingerprint(cursor, corpus_fingerprint)
        return count

    def delete_document(
        self,
        doc_id: str,
        *,
        corpus_fingerprint: str | None = None,
    ) -> int:
        with self._connection:
            cursor = self._connection.cursor()
            count = self._delete_document(cursor, doc_id)
            if corpus_fingerprint is not None:
                self._set_corpus_fingerprint(cursor, corpus_fingerprint)
        return count

    def replace_document(
        self,
        doc_id: str,
        records_by_collection: Mapping[str, Iterable[IncrementalBM25Record]],
        *,
        corpus_fingerprint: str | None = None,
    ) -> dict[str, int]:
        unknown = set(records_by_collection) - set(_COLLECTIONS)
        if unknown:
            raise ValueError(f"unknown collections: {sorted(unknown)}")
        normalized = {
            collection: tuple(records_by_collection.get(collection, ()))
            for collection in _COLLECTIONS
        }
        for records in normalized.values():
            if any(record.doc_id != doc_id for record in records):
                raise ValueError("replacement records must match doc_id")
        with self._connection:
            cursor = self._connection.cursor()
            removed = self._delete_document(cursor, doc_id)
            added = 0
            for collection in _COLLECTIONS:
                added += self._insert_records(
                    cursor,
                    collection,
                    normalized[collection],
                )
            if corpus_fingerprint is not None:
                self._set_corpus_fingerprint(cursor, corpus_fingerprint)
        return {"removed": removed, "added": added}

    def search(
        self,
        collection: str,
        query_tokens: list[str],
        top_k: int,
    ) -> list[IncrementalBM25Hit]:
        collection = self.validate_collection(collection)
        if (
            not query_tokens
            or isinstance(top_k, bool)
            or not isinstance(top_k, int)
            or top_k <= 0
        ):
            return []
        stats = self.collection_stats(collection)
        record_count = int(stats["record_count"])
        if record_count == 0:
            return []
        average_length = float(stats["average_length"])
        query_counts = Counter(
            token for token in query_tokens if isinstance(token, str) and token
        )
        scores: defaultdict[int, float] = defaultdict(float)
        sort_keys: dict[int, str] = {}
        for term, query_frequency in query_counts.items():
            rows = self._connection.execute(
                """
                SELECT
                    ts.document_frequency,
                    p.record_id,
                    p.term_frequency,
                    r.record_length,
                    r.sort_key
                FROM term_stats AS ts
                JOIN postings AS p
                  ON p.collection = ts.collection AND p.term = ts.term
                JOIN records AS r
                  ON r.record_id = p.record_id
                 AND r.collection = p.collection
                WHERE ts.collection = ? AND ts.term = ?
                """,
                (collection, term),
            ).fetchall()
            if not rows:
                continue
            document_frequency = int(rows[0]["document_frequency"])
            inverse_document_frequency = math.log(
                1
                + (record_count - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            for row in rows:
                record_id = int(row["record_id"])
                term_frequency = int(row["term_frequency"])
                record_length = int(row["record_length"])
                denominator = (
                    self.k1 * (1 - self.b + self.b * record_length / average_length)
                    + term_frequency
                )
                contribution = (
                    inverse_document_frequency * term_frequency / denominator
                    if denominator
                    else 0.0
                )
                scores[record_id] += query_frequency * contribution
                sort_keys[record_id] = str(row["sort_key"])
        ranked = sorted(
            (
                IncrementalBM25Hit(row_id=record_id, score=score)
                for record_id, score in scores.items()
                if score > 0
            ),
            key=lambda hit: (-hit.score, sort_keys[hit.row_id]),
        )
        return ranked[: min(top_k, record_count)]

    def validate(
        self,
        *,
        expected_identities: Mapping[str, set[str]] | None = None,
        corpus_fingerprint: str | None = None,
    ) -> None:
        integrity = self._connection.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise IncrementalBM25Error("incremental BM25 integrity check failed")
        if (
            corpus_fingerprint is not None
            and self.corpus_fingerprint() != corpus_fingerprint
        ):
            raise IncrementalBM25Error("incremental BM25 corpus fingerprint mismatch")
        for collection in _COLLECTIONS:
            actual_stats = self.collection_stats(collection)
            aggregate = self._connection.execute(
                """
                SELECT COUNT(*) AS record_count,
                       COALESCE(SUM(record_length), 0) AS total_length
                FROM records
                WHERE collection = ?
                """,
                (collection,),
            ).fetchone()
            if int(actual_stats["record_count"]) != int(
                aggregate["record_count"]
            ) or int(actual_stats["total_length"]) != int(aggregate["total_length"]):
                raise IncrementalBM25Error(
                    "incremental BM25 collection statistics mismatch"
                )
            expected_terms = {
                str(row["term"]): int(row["document_frequency"])
                for row in self._connection.execute(
                    """
                    SELECT term, COUNT(*) AS document_frequency
                    FROM postings
                    WHERE collection = ?
                    GROUP BY term
                    """,
                    (collection,),
                )
            }
            if self.term_stats(collection) != expected_terms:
                raise IncrementalBM25Error("incremental BM25 term statistics mismatch")
            if expected_identities is not None:
                actual_identities = set(self.record_identities(collection).values())
                if actual_identities != set(expected_identities.get(collection, set())):
                    raise IncrementalBM25Error(
                        "incremental BM25 record identity mismatch"
                    )

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if self.path is not None:
            try:
                if self.path.resolve() == destination.resolve():
                    self._connection.commit()
                    return
            except OSError:
                pass
        # The caller may already be writing to a transaction-named destination.
        # Avoid nesting that full name again: deep workspace staging paths can
        # otherwise hit the legacy Windows MAX_PATH boundary.
        temporary = destination.parent / f".tmp-{uuid.uuid4().hex}"
        target_connection = None
        try:
            target_connection = sqlite3.connect(str(temporary))
            self._connection.backup(target_connection)
            target_connection.close()
            target_connection = None
            replacement_target = str(destination)
            if os.name == "nt":
                resolved_target = str(destination.resolve())
                if not resolved_target.startswith("\\\\?\\"):
                    replacement_target = "\\\\?\\" + resolved_target
            os.replace(str(temporary), replacement_target)
        finally:
            if target_connection is not None:
                target_connection.close()
            temporary.unlink(missing_ok=True)


__all__ = [
    "IncrementalBM25",
    "IncrementalBM25Collection",
    "IncrementalBM25Error",
    "IncrementalBM25Hit",
    "IncrementalBM25Record",
    "SQLITE_BM25_SCHEMA_VERSION",
    "incremental_bm25_fingerprint",
]

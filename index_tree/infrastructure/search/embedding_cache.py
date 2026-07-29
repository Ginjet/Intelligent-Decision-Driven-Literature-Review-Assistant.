from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np


EMBEDDING_CACHE_SCHEMA_VERSION = 1
_GRANULARITIES = ("document", "section", "node")
_HASH_PREFIX = "sha256:"


class EmbeddingCacheError(RuntimeError):
    """Base error for persistent document-vector cache failures."""


class EmbeddingCacheCorruptError(EmbeddingCacheError):
    """Raised when cache metadata or a persisted vector is invalid."""


class EmbeddingCacheMissError(EmbeddingCacheError):
    """Raised when a caller forbids model calls and a vector is unavailable."""


@dataclass(frozen=True)
class EmbeddingCacheResolution:
    matrix: np.ndarray
    cache_keys: tuple[str, ...]
    hits: int
    misses: int
    corruptions: int
    reference_count: int

    def diagnostics(self) -> dict:
        return {
            "embedding_cache_hits": self.hits,
            "embedding_cache_misses": self.misses,
            "embedding_cache_corruptions": self.corruptions,
            "embedding_reference_count": self.reference_count,
        }


def _canonical_hash(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _HASH_PREFIX + hashlib.sha256(payload).hexdigest()


def _text_hash(text: str) -> str:
    return _HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def document_vector_config(recipe: dict) -> dict:
    """Return only configuration that changes persisted document vectors.

    Query instructions intentionally stay out of this projection. They change
    query vectors and the dense-index manifest, but not document embeddings.
    """
    if not isinstance(recipe, dict):
        raise TypeError("recipe must be an object")
    dimensions = recipe.get("dimensions")
    if (
        isinstance(dimensions, bool)
        or not isinstance(dimensions, int)
        or dimensions <= 0
    ):
        raise ValueError("recipe dimensions must be a positive integer")
    return {
        "schema_version": EMBEDDING_CACHE_SCHEMA_VERSION,
        "provider": str(recipe.get("provider", "")),
        "model": str(recipe.get("model", "")),
        "digest": str(recipe.get("digest", "")),
        "dimensions": dimensions,
        "document_recipe": str(recipe.get("document_recipe", "")),
        "normalization": str(recipe.get("normalization", "")),
    }


def document_vector_config_fingerprint(recipe: dict) -> str:
    return _canonical_hash(document_vector_config(recipe))


def embedding_cache_key(config_fingerprint: str, text_hash: str) -> str:
    if not isinstance(config_fingerprint, str) or not config_fingerprint.startswith(
        _HASH_PREFIX
    ):
        raise ValueError("config_fingerprint must be a sha256 fingerprint")
    if not isinstance(text_hash, str) or not text_hash.startswith(_HASH_PREFIX):
        raise ValueError("text_hash must be a sha256 fingerprint")
    return _canonical_hash(
        {
            "config_fingerprint": config_fingerprint,
            "text_hash": text_hash,
        }
    )


def _normalized_matrix(vectors: object, dimensions: int) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.size == 0:
        return np.empty((0, dimensions), dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] != dimensions:
        raise EmbeddingCacheCorruptError(
            f"Embedding matrix must have shape (n, {dimensions}), got {matrix.shape}."
        )
    if not np.isfinite(matrix).all():
        raise EmbeddingCacheCorruptError("Embedding matrix contains non-finite values.")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if np.any(norms <= 0) or not np.isfinite(norms).all():
        raise EmbeddingCacheCorruptError("Embedding matrix contains a zero vector.")
    return np.ascontiguousarray(matrix / norms, dtype=np.float32)


class WorkspaceEmbeddingCache:
    """SQLite cache for reusable document vectors and their logical references.

    The cache has no search API. A vector becomes queryable only after the dense
    index assigns a separate FAISS identifier to a current document identity.
    """

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path is not None else None
        self._memory_connection: sqlite3.Connection | None = None

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self.path is None:
            if self._memory_connection is None:
                self._memory_connection = sqlite3.connect(":memory:")
                self._initialize(self._memory_connection)
            connection = self._memory_connection
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            connection = sqlite3.connect(str(self.path))
        except sqlite3.Error as exc:
            raise EmbeddingCacheCorruptError(
                f"Cannot open embedding cache: {exc}"
            ) from exc
        try:
            self._initialize(connection)
            yield connection
        except sqlite3.DatabaseError as exc:
            connection.rollback()
            raise EmbeddingCacheCorruptError(
                f"Embedding cache is invalid: {exc}"
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _initialize(connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vectors (
                cache_key TEXT PRIMARY KEY,
                config_fingerprint TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                vector BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS refs (
                granularity TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                document_revision TEXT NOT NULL,
                node_id TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                PRIMARY KEY (granularity, doc_id, document_revision, node_id),
                FOREIGN KEY (cache_key) REFERENCES vectors(cache_key) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS refs_cache_key_idx ON refs(cache_key);
            """
        )
        row = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()
        if row is None:
            connection.execute(
                "INSERT INTO metadata(key, value) VALUES ('schema_version', ?)",
                (str(EMBEDDING_CACHE_SCHEMA_VERSION),),
            )
            connection.commit()
        elif row[0] != str(EMBEDDING_CACHE_SCHEMA_VERSION):
            raise EmbeddingCacheCorruptError(
                f"Unsupported embedding cache schema version: {row[0]!r}."
            )

    def close(self) -> None:
        if self._memory_connection is not None:
            self._memory_connection.close()
            self._memory_connection = None

    def copy_to(self, destination: str | Path) -> "WorkspaceEmbeddingCache":
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.unlink()
        with self._connection() as source:
            target = sqlite3.connect(str(destination))
            try:
                source.backup(target)
            finally:
                target.close()
        copied = WorkspaceEmbeddingCache(destination)
        with copied._connection():
            pass
        return copied

    @staticmethod
    def _row_specs(rows: Iterable[dict], recipe: dict) -> tuple[list[dict], str, int]:
        config_fingerprint = document_vector_config_fingerprint(recipe)
        dimensions = document_vector_config(recipe)["dimensions"]
        specs = []
        identities = set()
        for row in rows:
            if not isinstance(row, dict):
                raise TypeError("embedding rows must contain objects")
            granularity = row.get("granularity")
            if granularity not in _GRANULARITIES:
                raise ValueError(f"granularity must be one of {_GRANULARITIES}")
            doc_id = row.get("doc_id")
            revision = row.get("document_revision", row.get("revision"))
            node_id = "" if granularity == "document" else row.get("node_id")
            if not isinstance(doc_id, str) or not doc_id:
                raise ValueError("doc_id must be a non-empty string")
            if not isinstance(revision, str) or not revision:
                raise ValueError("document_revision must be a non-empty string")
            if not isinstance(node_id, str):
                raise ValueError("node_id must be a string")
            identity = (granularity, doc_id, revision, node_id)
            if identity in identities:
                raise ValueError(f"duplicate embedding identity: {identity!r}")
            identities.add(identity)

            text = row.get("embedding_text")
            text_hash = row.get("embedding_text_hash")
            if not isinstance(text, str):
                raise TypeError("embedding_text must be a string")
            if not isinstance(text_hash, str) or text_hash != _text_hash(text):
                raise ValueError("embedding_text_hash does not match embedding_text")
            specs.append(
                {
                    "granularity": granularity,
                    "doc_id": doc_id,
                    "document_revision": revision,
                    "node_id": node_id,
                    "text": text,
                    "text_hash": text_hash,
                    "cache_key": embedding_cache_key(config_fingerprint, text_hash),
                }
            )
        return specs, config_fingerprint, dimensions

    @staticmethod
    def _decode_vector(blob: object, dimensions: int) -> np.ndarray:
        if not isinstance(blob, (bytes, bytearray, memoryview)):
            raise EmbeddingCacheCorruptError("Cached vector must be a byte string.")
        raw = bytes(blob)
        if len(raw) != dimensions * np.dtype(np.float32).itemsize:
            raise EmbeddingCacheCorruptError("Cached vector byte length is invalid.")
        vector = np.frombuffer(raw, dtype=np.float32).copy()
        if not np.isfinite(vector).all():
            raise EmbeddingCacheCorruptError(
                "Cached vector contains non-finite values."
            )
        norm = float(np.linalg.norm(vector))
        if not math.isfinite(norm) or not math.isclose(
            norm, 1.0, rel_tol=1e-5, abs_tol=1e-5
        ):
            raise EmbeddingCacheCorruptError("Cached vector is not normalized.")
        return vector

    @staticmethod
    def _load_vectors(
        connection: sqlite3.Connection,
        cache_keys: Iterable[str],
        dimensions: int,
    ) -> tuple[dict[str, np.ndarray], set[str]]:
        vectors: dict[str, np.ndarray] = {}
        corrupt = set()
        keys = list(dict.fromkeys(cache_keys))
        for offset in range(0, len(keys), 500):
            batch = keys[offset : offset + 500]
            if not batch:
                continue
            placeholders = ",".join("?" for _ in batch)
            rows = connection.execute(
                "SELECT cache_key, dimensions, vector FROM vectors "
                f"WHERE cache_key IN ({placeholders})",
                batch,
            ).fetchall()
            for cache_key, stored_dimensions, blob in rows:
                try:
                    if stored_dimensions != dimensions:
                        raise EmbeddingCacheCorruptError(
                            "Cached vector dimensions do not match the active recipe."
                        )
                    vectors[cache_key] = WorkspaceEmbeddingCache._decode_vector(
                        blob,
                        dimensions,
                    )
                except EmbeddingCacheCorruptError:
                    corrupt.add(cache_key)
        return vectors, corrupt

    def resolve_rows(
        self,
        rows: Iterable[dict],
        recipe: dict,
        provider=None,
        *,
        allow_model: bool = True,
        synchronize_references: bool = True,
    ) -> EmbeddingCacheResolution:
        specs, config_fingerprint, dimensions = self._row_specs(rows, recipe)
        unique = {}
        for spec in specs:
            unique.setdefault(spec["cache_key"], spec)

        with self._connection() as connection:
            cached, corrupt = self._load_vectors(connection, unique, dimensions)
            missing_keys = [
                key for key in unique if key not in cached or key in corrupt
            ]
            if missing_keys and not allow_model:
                raise EmbeddingCacheMissError(
                    f"{len(missing_keys)} document vectors are unavailable while model calls are disabled."
                )
            generated = np.empty((0, dimensions), dtype=np.float32)
            if missing_keys:
                if provider is None:
                    raise EmbeddingCacheMissError(
                        "A provider is required to generate missing document vectors."
                    )
                if getattr(provider, "dimensions", dimensions) != dimensions:
                    raise EmbeddingCacheError(
                        "Embedding provider dimensions do not match the cache recipe."
                    )
                generated = _normalized_matrix(
                    provider.embed_documents(
                        [unique[key]["text"] for key in missing_keys]
                    ),
                    dimensions,
                )
                if generated.shape[0] != len(missing_keys):
                    raise EmbeddingCacheError(
                        "Embedding provider returned an unexpected number of vectors."
                    )

            with connection:
                for cache_key in corrupt:
                    connection.execute(
                        "DELETE FROM vectors WHERE cache_key = ?", (cache_key,)
                    )
                for cache_key, vector in zip(missing_keys, generated, strict=True):
                    spec = unique[cache_key]
                    connection.execute(
                        """
                        INSERT INTO vectors(
                            cache_key, config_fingerprint, text_hash, dimensions, vector
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            config_fingerprint = excluded.config_fingerprint,
                            text_hash = excluded.text_hash,
                            dimensions = excluded.dimensions,
                            vector = excluded.vector
                        """,
                        (
                            cache_key,
                            config_fingerprint,
                            spec["text_hash"],
                            dimensions,
                            sqlite3.Binary(
                                np.asarray(vector, dtype=np.float32).tobytes()
                            ),
                        ),
                    )
                    cached[cache_key] = np.asarray(vector, dtype=np.float32)

                if synchronize_references:
                    connection.execute("DELETE FROM refs")
                    connection.executemany(
                        """
                        INSERT INTO refs(
                            granularity, doc_id, document_revision, node_id, cache_key
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                spec["granularity"],
                                spec["doc_id"],
                                spec["document_revision"],
                                spec["node_id"],
                                spec["cache_key"],
                            )
                            for spec in specs
                        ],
                    )
                    connection.execute(
                        "DELETE FROM vectors WHERE cache_key NOT IN "
                        "(SELECT DISTINCT cache_key FROM refs)"
                    )

            matrix = (
                np.ascontiguousarray(
                    np.vstack([cached[spec["cache_key"]] for spec in specs]),
                    dtype=np.float32,
                )
                if specs
                else np.empty((0, dimensions), dtype=np.float32)
            )
            return EmbeddingCacheResolution(
                matrix=matrix,
                cache_keys=tuple(spec["cache_key"] for spec in specs),
                hits=len(unique) - len(missing_keys),
                misses=len(missing_keys),
                corruptions=len(corrupt),
                reference_count=len(specs),
            )

    def import_vectors(
        self,
        rows: Iterable[dict],
        vectors: object,
        recipe: dict,
        *,
        synchronize_references: bool = False,
    ) -> EmbeddingCacheResolution:
        specs, config_fingerprint, dimensions = self._row_specs(rows, recipe)
        matrix = _normalized_matrix(vectors, dimensions)
        if matrix.shape[0] != len(specs):
            raise EmbeddingCacheError(
                "Imported vector count does not match embedding rows."
            )
        by_key: dict[str, np.ndarray] = {}
        for spec, vector in zip(specs, matrix, strict=True):
            previous = by_key.get(spec["cache_key"])
            if previous is not None and not np.allclose(
                previous, vector, rtol=1e-6, atol=1e-6
            ):
                raise EmbeddingCacheCorruptError(
                    "The same cache key maps to conflicting imported vectors."
                )
            by_key[spec["cache_key"]] = vector
        with self._connection() as connection, connection:
            for cache_key, vector in by_key.items():
                spec = next(item for item in specs if item["cache_key"] == cache_key)
                connection.execute(
                    """
                    INSERT INTO vectors(
                        cache_key, config_fingerprint, text_hash, dimensions, vector
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        config_fingerprint = excluded.config_fingerprint,
                        text_hash = excluded.text_hash,
                        dimensions = excluded.dimensions,
                        vector = excluded.vector
                    """,
                    (
                        cache_key,
                        config_fingerprint,
                        spec["text_hash"],
                        dimensions,
                        sqlite3.Binary(np.asarray(vector, dtype=np.float32).tobytes()),
                    ),
                )
            if synchronize_references:
                connection.execute("DELETE FROM refs")
                connection.executemany(
                    """
                    INSERT INTO refs(
                        granularity, doc_id, document_revision, node_id, cache_key
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            spec["granularity"],
                            spec["doc_id"],
                            spec["document_revision"],
                            spec["node_id"],
                            spec["cache_key"],
                        )
                        for spec in specs
                    ],
                )
                connection.execute(
                    "DELETE FROM vectors WHERE cache_key NOT IN "
                    "(SELECT DISTINCT cache_key FROM refs)"
                )
        return EmbeddingCacheResolution(
            matrix=matrix,
            cache_keys=tuple(spec["cache_key"] for spec in specs),
            hits=0,
            misses=len(by_key),
            corruptions=0,
            reference_count=len(specs),
        )

    def snapshot(self) -> dict:
        with self._connection() as connection:
            vectors = connection.execute(
                "SELECT cache_key, config_fingerprint, text_hash, dimensions "
                "FROM vectors ORDER BY cache_key"
            ).fetchall()
            refs = connection.execute(
                "SELECT granularity, doc_id, document_revision, node_id, cache_key "
                "FROM refs ORDER BY granularity, doc_id, document_revision, node_id"
            ).fetchall()
        return {
            "schema_version": EMBEDDING_CACHE_SCHEMA_VERSION,
            "vector_count": len(vectors),
            "reference_count": len(refs),
            "vectors": [
                {
                    "cache_key": row[0],
                    "config_fingerprint": row[1],
                    "text_hash": row[2],
                    "dimensions": row[3],
                }
                for row in vectors
            ],
            "references": [
                {
                    "granularity": row[0],
                    "doc_id": row[1],
                    "document_revision": row[2],
                    "node_id": row[3],
                    "cache_key": row[4],
                }
                for row in refs
            ],
        }


__all__ = [
    "EMBEDDING_CACHE_SCHEMA_VERSION",
    "EmbeddingCacheCorruptError",
    "EmbeddingCacheError",
    "EmbeddingCacheMissError",
    "EmbeddingCacheResolution",
    "WorkspaceEmbeddingCache",
    "document_vector_config",
    "document_vector_config_fingerprint",
    "embedding_cache_key",
]

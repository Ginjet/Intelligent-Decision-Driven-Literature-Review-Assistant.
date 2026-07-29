from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Iterable

import numpy as np

try:  # FAISS is an optional import for legacy PageIndex use without Stage 2D.
    import faiss
except ImportError:  # pragma: no cover - exercised by dependency-error tests
    faiss = None

from ...domain._values import thaw_json
from .embedding_cache import (
    EmbeddingCacheError,
    EmbeddingCacheResolution,
    WorkspaceEmbeddingCache,
)
from .semantic import EmbeddingError
from .sidecar import build_document_semantic_rows, build_semantic_rows


FAISS_SCHEMA_VERSION = 2
LEGACY_FAISS_SCHEMA_VERSION = 1
_GRANULARITIES = ("document", "section", "node")
_MAX_VECTOR_ID = np.iinfo(np.int64).max


class DenseIndexError(RuntimeError):
    """Base error for dense-index failures."""


class DenseIndexUnavailableError(DenseIndexError):
    """Raised when FAISS is unavailable or a requested device cannot run."""


class DenseIndexCorruptError(DenseIndexError):
    """Raised when a persisted index does not match its manifest."""


def _sha256(value: object) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _row_identity(row: dict, granularity: str) -> tuple[str, str, str]:
    return (
        str(row.get("doc_id", "")),
        str(row.get("node_id", "")) if granularity != "document" else "",
        str(row.get("document_revision", row.get("revision", ""))),
    )


def _identity_sort_key(row: dict, granularity: str) -> tuple[str, str, str]:
    doc_id, node_id, revision = _row_identity(row, granularity)
    return doc_id, node_id, revision


def _content_hash(row: dict) -> str:
    return str(row.get("embedding_text_hash", row.get("content_hash", "")))


def _logical_registry_row(row: dict, granularity: str) -> dict:
    result = {
        "doc_id": row["doc_id"],
        "granularity": granularity,
        "document_revision": row["document_revision"],
        "content_hash": _content_hash(row),
    }
    if granularity != "document":
        result["node_id"] = row["node_id"]
    return result


def _content_free_registry_row(
    row: dict,
    granularity: str,
    vector_id: int | None = None,
) -> dict:
    result = _logical_registry_row(row, granularity)
    if vector_id is None:
        value = row.get("vector_id")
        if value is not None:
            vector_id = value
    if vector_id is not None:
        result["vector_id"] = int(vector_id)
    return result


def build_dense_rows(sidecars: list[dict]) -> dict[str, list[dict]]:
    """Build deterministic document, section and node rows from v2/v3 sidecars."""
    node_rows = build_semantic_rows(sidecars)
    document_rows = build_document_semantic_rows(sidecars)
    # Section rows represent the same logical nodes at a different query level.
    # Keep separate dictionaries so assigning their granularity cannot mutate
    # the corresponding node-level rows.
    section_rows = [dict(row) for row in node_rows if row.get("depth") == 0]
    for row in document_rows:
        row["granularity"] = "document"
    for row in section_rows:
        row["granularity"] = "section"
    for row in node_rows:
        row["granularity"] = "node"
    result = {
        "document": sorted(
            document_rows, key=lambda row: _identity_sort_key(row, "document")
        ),
        "section": sorted(
            section_rows, key=lambda row: _identity_sort_key(row, "section")
        ),
        "node": sorted(node_rows, key=lambda row: _identity_sort_key(row, "node")),
    }
    for granularity, rows in result.items():
        identities = [_row_identity(row, granularity) for row in rows]
        if len(identities) != len(set(identities)):
            raise DenseIndexError(f"Duplicate {granularity} dense-index identity.")
    return result


def _normalize_matrix(vectors: np.ndarray, dimensions: int) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.size == 0:
        return np.empty((0, dimensions), dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] != dimensions:
        raise DenseIndexError(
            f"Embedding matrix must have shape (n, {dimensions}), got {matrix.shape}."
        )
    if not np.isfinite(matrix).all():
        raise DenseIndexError("Embedding matrix contains non-finite values.")
    if matrix.shape[0]:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        if np.any(norms <= 0):
            raise DenseIndexError("Embedding matrix contains a zero vector.")
        matrix = matrix / norms
    return np.ascontiguousarray(matrix, dtype=np.float32)


def _flatten_rows(rows: dict[str, list[dict]]) -> list[dict]:
    return [row for granularity in _GRANULARITIES for row in rows[granularity]]


def _split_matrix(
    rows: dict[str, list[dict]],
    matrix: np.ndarray,
) -> dict[str, np.ndarray]:
    result = {}
    offset = 0
    for granularity in _GRANULARITIES:
        count = len(rows[granularity])
        result[granularity] = matrix[offset : offset + count]
        offset += count
    if offset != matrix.shape[0]:
        raise DenseIndexError("Embedding matrix does not match dense rows.")
    return result


def _delta_value(delta, name: str):
    if isinstance(delta, Mapping):
        return delta.get(name)
    return getattr(delta, name, None)


class WorkspaceDenseIndex:
    """Three exact FAISS indexes with stable IDs and a revision-checked registry."""

    def __init__(
        self, cache_root: str | os.PathLike | None, provider, device: str = "cpu"
    ):
        if faiss is None:
            raise DenseIndexUnavailableError(
                "FAISS is not installed. Install faiss-cpu to enable semantic search."
            )
        if device not in {"cpu", "gpu", "auto"}:
            raise ValueError("device must be 'cpu', 'gpu', or 'auto'")
        self.cache_root = Path(cache_root) if cache_root is not None else None
        self.provider = provider
        self.device = device
        self.runtime_device = "cpu"
        self.warnings: list[dict] = []
        self._gpu_resources = None
        self.rows: dict[str, list[dict]] = {
            granularity: [] for granularity in _GRANULARITIES
        }
        self.rows_by_vector_id: dict[str, dict[int, dict]] = {
            granularity: {} for granularity in _GRANULARITIES
        }
        self.cpu_indexes: dict[str, object] = {}
        self.query_indexes: dict[str, object] = {}
        self.manifest: dict | None = None
        self.ready = False

    @property
    def indexes(self) -> dict[str, object]:
        """Compatibility alias for the active query indexes."""
        return self.query_indexes

    @indexes.setter
    def indexes(self, value: dict[str, object]) -> None:
        # Existing tests and scale tooling inject CPU indexes through this name.
        self.cpu_indexes = dict(value)
        self.query_indexes = dict(value)

    def close(self) -> dict:
        """Release FAISS query indexes and device resources deterministically."""

        released = bool(
            self.cpu_indexes
            or self.query_indexes
            or self._gpu_resources is not None
            or self.ready
        )
        self.query_indexes = {}
        self.cpu_indexes = {}
        self._gpu_resources = None
        self.rows = {granularity: [] for granularity in _GRANULARITIES}
        self.rows_by_vector_id = {granularity: {} for granularity in _GRANULARITIES}
        self.manifest = None
        self.runtime_device = "cpu"
        self.warnings = []
        self.ready = False
        return {"released": released}

    @property
    def root(self) -> Path | None:
        return self.cache_root / "faiss" if self.cache_root is not None else None

    @property
    def embedding_cache_path(self) -> Path | None:
        if self.cache_root is None:
            return None
        return self.cache_root / "embeddings" / "cache.sqlite3"

    @staticmethod
    def _recipe(provider) -> dict:
        try:
            fingerprint = provider.model_fingerprint()
        except EmbeddingError as exc:
            raise DenseIndexError(
                f"Cannot resolve embedding model fingerprint: {exc}"
            ) from exc
        if hasattr(fingerprint, "as_dict"):
            fingerprint = fingerprint.as_dict()
        if not isinstance(fingerprint, dict):
            raise DenseIndexError(
                "model_fingerprint() must return a mapping or as_dict object"
            )
        return {
            "provider": fingerprint.get("provider", "ollama"),
            "model": fingerprint.get("model", getattr(provider, "model", "")),
            "digest": fingerprint.get("digest", ""),
            "dimensions": int(fingerprint.get("dimensions", provider.dimensions)),
            "query_instruction": getattr(provider, "query_instruction", ""),
            "normalization": "l2",
            "document_recipe": "doc_name+doc_description+root_titles+root_summaries",
        }

    @staticmethod
    def _expected_manifest(rows: dict[str, list[dict]], recipe: dict) -> dict:
        registries = {
            granularity: [
                _logical_registry_row(row, granularity) for row in rows[granularity]
            ]
            for granularity in _GRANULARITIES
        }
        row_fingerprints = {
            granularity: _sha256(registries[granularity])
            for granularity in _GRANULARITIES
        }
        logical = {
            "recipe": recipe,
            "row_fingerprints": row_fingerprints,
        }
        return {
            "schema_version": FAISS_SCHEMA_VERSION,
            "recipe": recipe,
            "row_fingerprints": row_fingerprints,
            "counts": {
                granularity: len(rows[granularity]) for granularity in _GRANULARITIES
            },
            "fingerprint": _sha256(logical),
        }

    @staticmethod
    def _manifest_with_allocator(expected: dict, next_vector_id: int) -> dict:
        if (
            isinstance(next_vector_id, bool)
            or not isinstance(next_vector_id, int)
            or next_vector_id <= 0
            or next_vector_id > _MAX_VECTOR_ID
        ):
            raise DenseIndexError("next_vector_id must be a positive int64 value")
        return {**expected, "next_vector_id": next_vector_id}

    @staticmethod
    def _logical_manifest(manifest: dict) -> dict:
        return {
            key: value for key, value in manifest.items() if key != "next_vector_id"
        }

    @staticmethod
    def _index_path(root: Path, granularity: str) -> Path:
        return root / f"{granularity}s.faiss"

    @staticmethod
    def _registry_path(root: Path, granularity: str) -> Path:
        return root / f"{granularity}s.rows.json"

    @staticmethod
    def _write_json(path: Path, value: dict | list) -> None:
        path.write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _index_ids(index) -> list[int]:
        if not isinstance(index, faiss.IndexIDMap2):
            raise DenseIndexCorruptError("Persisted FAISS index must be IndexIDMap2.")
        try:
            return [int(value) for value in faiss.vector_to_array(index.id_map)]
        except (AttributeError, RuntimeError, TypeError) as exc:
            raise DenseIndexCorruptError(
                "Cannot read FAISS stable identifiers."
            ) from exc

    @staticmethod
    def _validate_registry(
        registry: object,
        granularity: str,
        expected_rows: list[dict],
    ) -> tuple[list[dict], dict[int, dict], set[int]]:
        if not isinstance(registry, list):
            raise DenseIndexCorruptError("Dense row registry must be a list.")
        if len(registry) != len(expected_rows):
            raise DenseIndexCorruptError(
                "Dense row registry count does not match the manifest."
            )
        by_id = {}
        identities = set()
        normalized = []
        for item in registry:
            if not isinstance(item, dict):
                raise DenseIndexCorruptError("Dense row registry must contain objects.")
            vector_id = item.get("vector_id")
            if (
                isinstance(vector_id, bool)
                or not isinstance(vector_id, int)
                or vector_id <= 0
                or vector_id > _MAX_VECTOR_ID
                or vector_id in by_id
            ):
                raise DenseIndexCorruptError(
                    "Dense row registry contains an invalid vector ID."
                )
            identity = _row_identity(item, granularity)
            if identity in identities:
                raise DenseIndexCorruptError(
                    "Dense row registry contains a duplicate identity."
                )
            identities.add(identity)
            normalized_item = _content_free_registry_row(item, granularity, vector_id)
            normalized.append(normalized_item)
            by_id[vector_id] = normalized_item
        expected_logical = [
            _logical_registry_row(row, granularity) for row in expected_rows
        ]
        actual_logical = [
            _logical_registry_row(row, granularity)
            for row in sorted(
                normalized, key=lambda row: _identity_sort_key(row, granularity)
            )
        ]
        if actual_logical != expected_logical:
            raise DenseIndexCorruptError(
                "Dense row registry does not match current identities."
            )
        normalized.sort(key=lambda row: _identity_sort_key(row, granularity))
        return normalized, by_id, set(by_id)

    def _load_snapshot_from_rows(
        self,
        root: Path,
        expected: dict,
        expected_rows: dict[str, list[dict]],
    ) -> tuple[
        dict, dict[str, list[dict]], dict[str, dict[int, dict]], dict[str, object]
    ]:
        # `_read_snapshot` needs the actual rows to distinguish a valid logical
        # fingerprint from a registry whose identities were reordered or replaced.
        try:
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise DenseIndexCorruptError(
                "Dense index manifest cannot be read."
            ) from exc
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != FAISS_SCHEMA_VERSION
        ):
            raise DenseIndexCorruptError(
                "Persisted FAISS schema is not the current format."
            )
        if self._logical_manifest(manifest) != expected:
            raise DenseIndexCorruptError(
                "Dense index manifest does not match current rows."
            )
        next_vector_id = manifest.get("next_vector_id")
        if (
            isinstance(next_vector_id, bool)
            or not isinstance(next_vector_id, int)
            or next_vector_id <= 0
            or next_vector_id > _MAX_VECTOR_ID
        ):
            raise DenseIndexCorruptError("Dense index allocator is invalid.")

        loaded_rows = {}
        rows_by_id = {}
        loaded_indexes = {}
        all_ids: set[int] = set()
        for granularity in _GRANULARITIES:
            try:
                registry = json.loads(
                    self._registry_path(root, granularity).read_text(encoding="utf-8")
                )
                index = faiss.read_index(str(self._index_path(root, granularity)))
            except (
                OSError,
                ValueError,
                TypeError,
                json.JSONDecodeError,
                RuntimeError,
            ) as exc:
                raise DenseIndexCorruptError(
                    f"Cannot load {granularity} dense index."
                ) from exc
            if index.d != self.provider.dimensions:
                raise DenseIndexCorruptError(
                    "Dense index dimensions do not match the provider."
                )
            rows, by_id, registry_ids = self._validate_registry(
                registry,
                granularity,
                expected_rows[granularity],
            )
            index_ids = self._index_ids(index)
            if len(index_ids) != len(set(index_ids)):
                raise DenseIndexCorruptError(
                    "FAISS contains duplicate stable identifiers."
                )
            if set(index_ids) != registry_ids or index.ntotal != len(rows):
                raise DenseIndexCorruptError(
                    "FAISS IDs and the dense row registry differ."
                )
            if all_ids & registry_ids:
                raise DenseIndexCorruptError(
                    "FAISS identifiers must be unique across granularities."
                )
            all_ids.update(registry_ids)
            loaded_rows[granularity] = rows
            rows_by_id[granularity] = by_id
            loaded_indexes[granularity] = index
        if all_ids and next_vector_id <= max(all_ids):
            raise DenseIndexCorruptError(
                "Dense index allocator overlaps an existing identifier."
            )
        return manifest, loaded_rows, rows_by_id, loaded_indexes

    def _load_manifest(
        self, root: Path, expected: dict, rows: dict[str, list[dict]]
    ) -> bool:
        try:
            manifest, loaded_rows, rows_by_id, indexes = self._load_snapshot_from_rows(
                root,
                expected,
                rows,
            )
        except DenseIndexCorruptError:
            return False
        self.rows = loaded_rows
        self.rows_by_vector_id = rows_by_id
        self.cpu_indexes = indexes
        self.manifest = manifest
        self._activate_device()
        return True

    def _activate_device(self) -> None:
        self.runtime_device = "cpu"
        self.warnings = []
        self._gpu_resources = None
        self.query_indexes = dict(self.cpu_indexes)
        if self.device == "cpu":
            return
        can_gpu = all(
            hasattr(faiss, name)
            for name in ("StandardGpuResources", "index_cpu_to_gpu")
        )
        if can_gpu:
            try:
                resources = faiss.StandardGpuResources()
                self.query_indexes = {
                    granularity: faiss.index_cpu_to_gpu(resources, 0, index)
                    for granularity, index in self.cpu_indexes.items()
                }
                self._gpu_resources = resources
                self.runtime_device = "gpu"
                return
            except Exception as exc:
                self.query_indexes = dict(self.cpu_indexes)
                if self.device == "gpu":
                    raise DenseIndexUnavailableError(
                        f"FAISS GPU device is unavailable: {exc}"
                    ) from exc
        elif self.device == "gpu":
            raise DenseIndexUnavailableError(
                "FAISS GPU APIs are unavailable in this environment."
            )
        if self.device == "auto":
            message = "FAISS GPU unavailable; using CPU dense indexes."
            self.warnings.append(
                {
                    "code": "faiss_gpu_unavailable",
                    "message": message,
                }
            )
            warnings.warn(message, RuntimeWarning, stacklevel=2)

    def _build_index(
        self, vectors: np.ndarray, vector_ids: np.ndarray | None = None
    ) -> object:
        index = faiss.IndexIDMap2(faiss.IndexFlatIP(self.provider.dimensions))
        if vectors.shape[0]:
            if vector_ids is None:
                raise DenseIndexError(
                    "Stable vector IDs are required for non-empty indexes."
                )
            ids = np.asarray(vector_ids, dtype=np.int64)
            if ids.shape != (vectors.shape[0],):
                raise DenseIndexError("Stable vector ID count does not match vectors.")
            index.add_with_ids(vectors, ids)
        return index

    @staticmethod
    def _allocate_ids(count: int, next_vector_id: int) -> tuple[np.ndarray, int]:
        if count < 0:
            raise DenseIndexError("Vector ID allocation count cannot be negative.")
        if count == 0:
            return np.empty((0,), dtype=np.int64), next_vector_id
        last = next_vector_id + count - 1
        new_next = last + 1
        if next_vector_id <= 0 or last >= _MAX_VECTOR_ID or new_next > _MAX_VECTOR_ID:
            raise DenseIndexError("Stable vector ID allocator exhausted int64 values.")
        return np.arange(next_vector_id, new_next, dtype=np.int64), new_next

    def _build_state(
        self,
        rows: dict[str, list[dict]],
        vectors: dict[str, np.ndarray],
        recipe: dict,
        *,
        next_vector_id: int = 1,
    ) -> tuple[
        dict, dict[str, list[dict]], dict[str, dict[int, dict]], dict[str, object]
    ]:
        registries = {}
        rows_by_id = {}
        indexes = {}
        allocator = next_vector_id
        for granularity in _GRANULARITIES:
            ids, allocator = self._allocate_ids(len(rows[granularity]), allocator)
            registry = [
                _content_free_registry_row(row, granularity, int(vector_id))
                for row, vector_id in zip(rows[granularity], ids, strict=True)
            ]
            registries[granularity] = registry
            rows_by_id[granularity] = {row["vector_id"]: row for row in registry}
            indexes[granularity] = self._build_index(vectors[granularity], ids)
        manifest = self._manifest_with_allocator(
            self._expected_manifest(rows, recipe),
            allocator,
        )
        return manifest, registries, rows_by_id, indexes

    def _write_snapshot(
        self,
        root: Path,
        rows: dict[str, list[dict]],
        indexes: dict[str, object],
        manifest: dict,
    ) -> None:
        root.mkdir(parents=True, exist_ok=False)
        for granularity in _GRANULARITIES:
            faiss.write_index(
                indexes[granularity], str(self._index_path(root, granularity))
            )
            self._write_json(self._registry_path(root, granularity), rows[granularity])
        self._write_json(root / "manifest.json", manifest)

    def _persist(
        self,
        rows: dict[str, list[dict]],
        manifest: dict,
        indexes: dict[str, object] | None = None,
    ) -> None:
        if self.root is None:
            return
        root = self.root
        root.parent.mkdir(parents=True, exist_ok=True)
        staging = root.with_name(f"{root.name}.staging-{os.getpid()}-{time.time_ns()}")
        backup = root.with_name(f"{root.name}.backup-{os.getpid()}-{time.time_ns()}")
        try:
            self._write_snapshot(staging, rows, indexes or self.cpu_indexes, manifest)
            if root.exists():
                os.replace(root, backup)
            os.replace(staging, root)
            if backup.exists():
                shutil.rmtree(backup)
        except BaseException:
            if root.exists() and not staging.exists() and backup.exists():
                shutil.rmtree(root, ignore_errors=True)
            if backup.exists() and not root.exists():
                os.replace(backup, root)
            shutil.rmtree(staging, ignore_errors=True)
            raise

    @staticmethod
    def _cache_at(cache_root: Path | None) -> WorkspaceEmbeddingCache:
        path = (
            None if cache_root is None else cache_root / "embeddings" / "cache.sqlite3"
        )
        return WorkspaceEmbeddingCache(path)

    def _resolve_vectors(
        self,
        rows: dict[str, list[dict]],
        recipe: dict,
        cache: WorkspaceEmbeddingCache,
        *,
        allow_model: bool,
    ) -> tuple[dict[str, np.ndarray], EmbeddingCacheResolution]:
        try:
            resolution = cache.resolve_rows(
                _flatten_rows(rows),
                recipe,
                self.provider if allow_model else None,
                allow_model=allow_model,
                synchronize_references=True,
            )
        except (EmbeddingCacheError, EmbeddingError) as exc:
            raise DenseIndexError(f"Cannot prepare document vectors: {exc}") from exc
        return _split_matrix(rows, resolution.matrix), resolution

    def ensure_ready(self, sidecars: list[dict], force_rebuild: bool = False) -> dict:
        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        rows = build_dense_rows(sidecars)
        recipe = self._recipe(self.provider)
        if recipe["dimensions"] != self.provider.dimensions:
            raise DenseIndexError(
                "Embedding model dimensions do not match provider dimensions."
            )
        expected = self._expected_manifest(rows, recipe)
        started = time.perf_counter()
        if not force_rebuild and self.root is not None and self.root.exists():
            if self._load_manifest(self.root, expected, rows):
                self.ready = True
                return {
                    "action": "loaded",
                    "index_rebuilt": False,
                    "runtime_device": self.runtime_device,
                    "manifest": self.manifest,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                    "warnings": list(self.warnings),
                    "embedding_cache_hits": 0,
                    "embedding_cache_misses": 0,
                }

        vectors, resolution = self._resolve_vectors(
            rows,
            recipe,
            self._cache_at(self.cache_root),
            allow_model=True,
        )
        manifest, registries, rows_by_id, indexes = self._build_state(
            rows, vectors, recipe
        )
        self.cpu_indexes = indexes
        self.rows = registries
        self.rows_by_vector_id = rows_by_id
        self.manifest = manifest
        self._persist(registries, manifest)
        self._activate_device()
        self.ready = True
        return {
            "action": "rebuilt",
            "index_rebuilt": True,
            "runtime_device": self.runtime_device,
            "manifest": self.manifest,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            "warnings": list(self.warnings),
            **resolution.diagnostics(),
        }

    def load_existing(self, sidecars: list[dict]) -> dict:
        """Load a published FAISS snapshot without rebuilding live storage."""

        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        if self.root is None or not self.root.is_dir():
            raise DenseIndexCorruptError(
                "Published dense index is missing its FAISS directory."
            )
        rows = build_dense_rows(sidecars)
        recipe = self._recipe(self.provider)
        if recipe["dimensions"] != self.provider.dimensions:
            raise DenseIndexError(
                "Embedding model dimensions do not match provider dimensions."
            )
        expected = self._expected_manifest(rows, recipe)
        started = time.perf_counter()
        if not self._load_manifest(self.root, expected, rows):
            raise DenseIndexCorruptError(
                "Published dense index is missing or does not match the workspace."
            )
        self.ready = True
        return {
            "action": "loaded",
            "index_rebuilt": False,
            "runtime_device": self.runtime_device,
            "manifest": self.manifest,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            "warnings": list(self.warnings),
            "embedding_cache_hits": 0,
            "embedding_cache_misses": 0,
        }

    def _copy_embedding_cache(self, output_cache_root: Path) -> WorkspaceEmbeddingCache:
        destination = output_cache_root / "embeddings" / "cache.sqlite3"
        try:
            if (
                self.embedding_cache_path is not None
                and self.embedding_cache_path.exists()
            ):
                return WorkspaceEmbeddingCache(self.embedding_cache_path).copy_to(
                    destination
                )
            return WorkspaceEmbeddingCache(destination)
        except EmbeddingCacheError as exc:
            raise DenseIndexError(f"Cannot copy the embedding cache: {exc}") from exc

    def _staged_output_root(self, output_cache_root: str | os.PathLike) -> Path:
        output = Path(output_cache_root).resolve()
        if self.cache_root is not None and output == self.cache_root.resolve():
            raise ValueError(
                "staged dense-index output must differ from the active cache root"
            )
        return output

    @staticmethod
    def _replace_sidecar(
        sidecars: list[dict],
        doc_id: str,
        replacement: Mapping[str, object] | None,
    ) -> list[dict]:
        result = [item for item in sidecars if item.get("doc_id") != doc_id]
        if replacement is not None:
            result.append(thaw_json(replacement, "previous_sidecar"))
        return sorted(result, key=lambda item: item.get("doc_id", ""))

    def _previous_sidecars(self, sidecars: list[dict], delta) -> list[dict]:
        action = _delta_value(delta, "action")
        doc_id = _delta_value(delta, "doc_id")
        previous = _delta_value(delta, "previous_sidecar")
        current = _delta_value(delta, "sidecar")
        if action not in {"add", "update", "delete"}:
            raise ValueError("delta action must be add, update, or delete")
        if not isinstance(doc_id, str) or not doc_id:
            raise ValueError("delta doc_id must be a non-empty string")
        if action == "add":
            if not isinstance(current, Mapping):
                raise ValueError("add delta requires sidecar")
            return self._replace_sidecar(sidecars, doc_id, None)
        if not isinstance(previous, Mapping):
            raise ValueError(f"{action} delta requires previous_sidecar")
        return self._replace_sidecar(sidecars, doc_id, previous)

    def _read_manifest_only(self, root: Path) -> dict:
        try:
            value = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise DenseIndexCorruptError(
                "Dense index manifest cannot be read."
            ) from exc
        if not isinstance(value, dict):
            raise DenseIndexCorruptError("Dense index manifest must be an object.")
        return value

    def persisted_recipe(self) -> dict | None:
        """Return the on-disk recipe without contacting the embedding provider."""
        if self.root is None or not self.root.exists():
            return None
        recipe = self._read_manifest_only(self.root).get("recipe")
        if not isinstance(recipe, dict):
            raise DenseIndexCorruptError("Current dense index recipe is unavailable.")
        return dict(recipe)

    def _clone_loaded_state(
        self,
        indexes: dict[str, object],
    ) -> dict[str, object]:
        try:
            return {
                granularity: faiss.clone_index(index)
                for granularity, index in indexes.items()
            }
        except (AttributeError, RuntimeError) as exc:
            raise DenseIndexError(
                "Cannot clone the current CPU dense indexes."
            ) from exc

    def _import_snapshot_vectors(
        self,
        cache: WorkspaceEmbeddingCache,
        rows: dict[str, list[dict]],
        registries: dict[str, list[dict]],
        indexes: dict[str, object],
        recipe: dict,
    ) -> None:
        imported_rows = []
        imported_vectors = []
        for granularity in _GRANULARITIES:
            row_by_identity = {
                _row_identity(row, granularity): row for row in rows[granularity]
            }
            for registry in registries[granularity]:
                identity = _row_identity(registry, granularity)
                row = row_by_identity.get(identity)
                if row is None:
                    raise DenseIndexCorruptError(
                        "Dense registry identity is absent from source sidecars."
                    )
                try:
                    vector = indexes[granularity].reconstruct(registry["vector_id"])
                except (KeyError, RuntimeError) as exc:
                    raise DenseIndexCorruptError(
                        "Cannot reconstruct a current FAISS vector."
                    ) from exc
                imported_rows.append(row)
                imported_vectors.append(vector)
        matrix = (
            np.ascontiguousarray(np.vstack(imported_vectors), dtype=np.float32)
            if imported_vectors
            else np.empty((0, self.provider.dimensions), dtype=np.float32)
        )
        try:
            cache.import_vectors(imported_rows, matrix, recipe)
        except EmbeddingCacheError as exc:
            raise DenseIndexError(
                f"Cannot import current FAISS vectors: {exc}"
            ) from exc

    def _import_legacy_vectors(
        self,
        cache: WorkspaceEmbeddingCache,
        source_sidecars: list[dict],
        recipe: dict,
    ) -> None:
        if self.root is None or not self.root.exists():
            return
        manifest = self._read_manifest_only(self.root)
        if manifest.get("schema_version") != LEGACY_FAISS_SCHEMA_VERSION:
            return
        source_rows = build_dense_rows(source_sidecars)
        expected = self._expected_manifest(source_rows, recipe)
        for key in ("recipe", "row_fingerprints", "counts", "fingerprint"):
            if manifest.get(key) != expected.get(key):
                raise DenseIndexCorruptError(
                    "Legacy dense index does not match source sidecars."
                )
        imported_rows = []
        imported_vectors = []
        for granularity in _GRANULARITIES:
            try:
                registry = json.loads(
                    self._registry_path(self.root, granularity).read_text(
                        encoding="utf-8"
                    )
                )
                index = faiss.read_index(str(self._index_path(self.root, granularity)))
            except (OSError, RuntimeError, json.JSONDecodeError) as exc:
                raise DenseIndexCorruptError("Cannot read legacy dense index.") from exc
            expected_registry = [
                _logical_registry_row(row, granularity)
                for row in source_rows[granularity]
            ]
            if registry != expected_registry or index.ntotal != len(expected_registry):
                raise DenseIndexCorruptError(
                    "Legacy dense index registry does not match source sidecars."
                )
            if isinstance(index, faiss.IndexIDMap2):
                raise DenseIndexCorruptError(
                    "Legacy dense index unexpectedly contains stable IDs."
                )
            for position, row in enumerate(source_rows[granularity]):
                try:
                    vector = index.reconstruct(position)
                except RuntimeError as exc:
                    raise DenseIndexCorruptError(
                        "Cannot reconstruct a legacy FAISS vector."
                    ) from exc
                imported_rows.append(row)
                imported_vectors.append(vector)
        matrix = (
            np.ascontiguousarray(np.vstack(imported_vectors), dtype=np.float32)
            if imported_vectors
            else np.empty((0, self.provider.dimensions), dtype=np.float32)
        )
        try:
            cache.import_vectors(imported_rows, matrix, recipe)
        except EmbeddingCacheError as exc:
            raise DenseIndexError(f"Cannot import legacy FAISS vectors: {exc}") from exc

    def apply_document_delta(
        self,
        sidecars: list[dict],
        delta,
        output_cache_root: str | os.PathLike,
        *,
        allow_model: bool | None = None,
    ) -> dict:
        """Prepare a v2 FAISS snapshot by changing one document.

        The active in-memory indexes and current workspace files are never
        mutated. `output_cache_root` is the staged `_search` directory that a
        later workspace transaction may publish.
        """
        if self.root is None or not self.root.exists():
            return {
                "action": "deferred",
                "index_rebuilt": False,
                "output_root": None,
                "prepared_paths": {},
                "embedding_cache_hits": 0,
                "embedding_cache_misses": 0,
            }
        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        action = _delta_value(delta, "action")
        doc_id = _delta_value(delta, "doc_id")
        if allow_model is None:
            allow_model = action != "delete"
        if action == "delete" and allow_model:
            raise ValueError("delete dense-index preparation cannot enable model calls")

        current_manifest = self._read_manifest_only(self.root)
        if action == "delete":
            recipe = current_manifest.get("recipe")
            if not isinstance(recipe, dict):
                raise DenseIndexCorruptError(
                    "Current dense index recipe is unavailable."
                )
        else:
            recipe = self._recipe(self.provider)
        target_rows = build_dense_rows(sidecars)
        previous_sidecars = self._previous_sidecars(sidecars, delta)
        previous_rows = build_dense_rows(previous_sidecars)
        previous_expected = self._expected_manifest(previous_rows, recipe)
        if (
            current_manifest.get("schema_version") != FAISS_SCHEMA_VERSION
            or self._logical_manifest(current_manifest) != previous_expected
        ):
            return self.rebuild_from_sidecars(
                sidecars,
                output_cache_root,
                recipe=recipe,
                allow_model=bool(allow_model),
                source_sidecars=previous_sidecars,
            )
        manifest, current_registries, _, current_indexes = (
            self._load_snapshot_from_rows(
                self.root,
                previous_expected,
                previous_rows,
            )
        )

        output_cache_root = self._staged_output_root(output_cache_root)
        output_faiss_root = output_cache_root / "faiss"
        if output_faiss_root.exists():
            shutil.rmtree(output_faiss_root)
        cache = self._copy_embedding_cache(output_cache_root)
        if not allow_model:
            # A deletion can repair a missing or corrupt staged cache from the
            # still-valid current CPU index without contacting the model.
            self._import_snapshot_vectors(
                cache,
                previous_rows,
                current_registries,
                current_indexes,
                recipe,
            )
        vectors, resolution = self._resolve_vectors(
            target_rows,
            recipe,
            cache,
            allow_model=bool(allow_model),
        )
        vector_by_identity = {
            _row_identity(row, granularity): vector
            for granularity in _GRANULARITIES
            for row, vector in zip(
                target_rows[granularity], vectors[granularity], strict=True
            )
        }
        indexes = self._clone_loaded_state(current_indexes)
        registries = {
            granularity: [dict(row) for row in current_registries[granularity]]
            for granularity in _GRANULARITIES
        }
        next_vector_id = manifest["next_vector_id"]
        for granularity in _GRANULARITIES:
            removed_ids = [
                row["vector_id"]
                for row in registries[granularity]
                if row["doc_id"] == doc_id
            ]
            if removed_ids:
                indexes[granularity].remove_ids(np.asarray(removed_ids, dtype=np.int64))
            registries[granularity] = [
                row for row in registries[granularity] if row["doc_id"] != doc_id
            ]
            additions = [
                row for row in target_rows[granularity] if row["doc_id"] == doc_id
            ]
            ids, next_vector_id = self._allocate_ids(len(additions), next_vector_id)
            if additions:
                addition_vectors = np.ascontiguousarray(
                    np.vstack(
                        [
                            vector_by_identity[_row_identity(row, granularity)]
                            for row in additions
                        ]
                    ),
                    dtype=np.float32,
                )
                indexes[granularity].add_with_ids(addition_vectors, ids)
                registries[granularity].extend(
                    _content_free_registry_row(row, granularity, int(vector_id))
                    for row, vector_id in zip(additions, ids, strict=True)
                )
            registries[granularity].sort(
                key=lambda row: _identity_sort_key(row, granularity)
            )

        expected = self._expected_manifest(target_rows, recipe)
        prepared_manifest = self._manifest_with_allocator(expected, next_vector_id)
        self._write_snapshot(output_faiss_root, registries, indexes, prepared_manifest)
        # Reload the just-written result to catch ID-map or registry corruption
        # before a workspace transaction is allowed to publish it.
        self._load_snapshot_from_rows(output_faiss_root, expected, target_rows)
        return {
            "action": "updated",
            "index_rebuilt": False,
            "output_root": str(output_faiss_root),
            "prepared_paths": {
                "embedding_cache": str(
                    output_cache_root / "embeddings" / "cache.sqlite3"
                ),
                "faiss": str(output_faiss_root),
            },
            "manifest": prepared_manifest,
            **resolution.diagnostics(),
        }

    def rebuild_from_sidecars(
        self,
        sidecars: list[dict],
        output_cache_root: str | os.PathLike,
        *,
        recipe: dict | None = None,
        allow_model: bool = True,
        source_sidecars: list[dict] | None = None,
    ) -> dict:
        """Prepare a complete v2 snapshot under a staged `_search` root."""
        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        if recipe is None:
            if not allow_model:
                raise ValueError("recipe is required when model calls are disabled")
            recipe = self._recipe(self.provider)
        rows = build_dense_rows(sidecars)
        output_cache_root = self._staged_output_root(output_cache_root)
        output_faiss_root = output_cache_root / "faiss"
        if output_faiss_root.exists():
            shutil.rmtree(output_faiss_root)
        cache = self._copy_embedding_cache(output_cache_root)
        if source_sidecars is not None:
            try:
                current_manifest = (
                    self._read_manifest_only(self.root) if self.root else {}
                )
            except DenseIndexCorruptError:
                if not allow_model:
                    raise
                current_manifest = {}
            same_recipe = current_manifest.get("recipe") == recipe
            if (
                current_manifest.get("schema_version") == FAISS_SCHEMA_VERSION
                and same_recipe
            ):
                try:
                    source_rows = build_dense_rows(source_sidecars)
                    source_expected = self._expected_manifest(source_rows, recipe)
                    _, source_registries, _, source_indexes = (
                        self._load_snapshot_from_rows(
                            self.root,
                            source_expected,
                            source_rows,
                        )
                    )
                    self._import_snapshot_vectors(
                        cache,
                        source_rows,
                        source_registries,
                        source_indexes,
                        recipe,
                    )
                except DenseIndexCorruptError:
                    # The copied cache may still contain every required vector.
                    # Let resolution decide whether a model-free rebuild is
                    # possible instead of trusting a corrupt FAISS snapshot.
                    pass
            elif (
                current_manifest.get("schema_version") == LEGACY_FAISS_SCHEMA_VERSION
                and same_recipe
            ):
                try:
                    self._import_legacy_vectors(cache, source_sidecars, recipe)
                except DenseIndexCorruptError:
                    pass
            elif not allow_model:
                raise DenseIndexCorruptError(
                    "Current dense vectors cannot satisfy a model-free rebuild."
                )
        vectors, resolution = self._resolve_vectors(
            rows,
            recipe,
            cache,
            allow_model=allow_model,
        )
        manifest, registries, _, indexes = self._build_state(rows, vectors, recipe)
        self._write_snapshot(output_faiss_root, registries, indexes, manifest)
        self._load_snapshot_from_rows(
            output_faiss_root,
            self._expected_manifest(rows, recipe),
            rows,
        )
        return {
            "action": "rebuilt",
            "index_rebuilt": True,
            "output_root": str(output_faiss_root),
            "prepared_paths": {
                "embedding_cache": str(
                    output_cache_root / "embeddings" / "cache.sqlite3"
                ),
                "faiss": str(output_faiss_root),
            },
            "manifest": manifest,
            **resolution.diagnostics(),
        }

    def search(
        self,
        query_vector: np.ndarray,
        granularity: str,
        top_k: int | None = None,
        doc_ids: Iterable[str] | None = None,
    ) -> list[dict]:
        if not self.ready:
            raise DenseIndexError("Dense index is not ready.")
        if granularity not in _GRANULARITIES:
            raise ValueError(f"granularity must be one of {_GRANULARITIES}")
        if top_k is not None and (
            isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0
        ):
            raise ValueError("top_k must be a positive integer")
        allowed = set(doc_ids) if doc_ids is not None else None
        index = self.query_indexes[granularity]
        rows_by_id = self.rows_by_vector_id[granularity]
        vector = np.asarray(query_vector, dtype=np.float32).reshape(1, -1)
        vector = _normalize_matrix(vector, self.provider.dimensions)
        if not rows_by_id:
            return []
        scores, ids = index.search(vector, len(rows_by_id))
        hits = []
        for raw_rank, vector_id in enumerate(ids[0], 1):
            if vector_id < 0:
                continue
            row = rows_by_id.get(int(vector_id))
            if row is None:
                raise DenseIndexCorruptError(
                    f"FAISS returned unknown stable vector ID: {int(vector_id)}."
                )
            if allowed is not None and row["doc_id"] not in allowed:
                continue
            hit = {
                "doc_id": row["doc_id"],
                "document_revision": row["document_revision"],
                "granularity": granularity,
                "raw_backend_rank": raw_rank,
                "score": float(scores[0][raw_rank - 1]),
            }
            if granularity != "document":
                hit["node_id"] = row["node_id"]
            hits.append(hit)
        hits.sort(
            key=lambda hit: (
                -hit["score"],
                hit["doc_id"],
                hit.get("node_id", ""),
            )
        )
        for backend_rank, hit in enumerate(hits, 1):
            hit["backend_rank"] = backend_rank
        return hits if top_k is None else hits[:top_k]

    def search_text(
        self,
        query: str,
        levels: Iterable[str] | None = None,
        top_k: int = 10,
        doc_ids: Iterable[str] | None = None,
    ) -> dict[str, list[dict]]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        vector = self.provider.embed_query(query)
        selected = tuple(levels or _GRANULARITIES)
        return {
            level: self.search(vector, level, top_k=top_k, doc_ids=doc_ids)
            for level in selected
        }


__all__ = [
    "DenseIndexCorruptError",
    "DenseIndexError",
    "DenseIndexUnavailableError",
    "FAISS_SCHEMA_VERSION",
    "LEGACY_FAISS_SCHEMA_VERSION",
    "WorkspaceDenseIndex",
    "build_dense_rows",
]

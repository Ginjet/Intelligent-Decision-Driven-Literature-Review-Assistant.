from __future__ import annotations

from collections.abc import Mapping
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import time
import unicodedata
import uuid
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Protocol

import bm25s

from ...domain._values import thaw_json

from .incremental_bm25 import (
    IncrementalBM25,
    IncrementalBM25Error,
    IncrementalBM25Record,
    incremental_bm25_fingerprint,
)
from .analyzer import (
    analyze,
    analyzer_fingerprint,
    normalize_search_text,
    token_values,
    weighted_tokens,
)


INDEX_SCHEMA_VERSION = 2
_FINGERPRINT_RE = re.compile(r"^sha256[0-9a-f]{64}$")


@dataclass(frozen=True)
class BM25Hit:
    row_id: int
    score: float


class BM25Backend(Protocol):
    @property
    def fingerprint(self) -> str:
        raise RuntimeError("Protocol methods are not called directly.")

    def build(self, tokenized_corpus: list[list[str]]) -> None:
        raise RuntimeError("Protocol methods are not called directly.")

    def search(self, query_tokens: list[str], top_k: int) -> list[BM25Hit]:
        raise RuntimeError("Protocol methods are not called directly.")

    def save(self, path: Path) -> None:
        raise RuntimeError("Protocol methods are not called directly.")

    @classmethod
    def load(cls, path: Path) -> "BM25Backend":
        raise RuntimeError("Protocol methods are not called directly.")


class SearchUnavailableError(RuntimeError):
    """Raised when the workspace search index cannot be made available."""


@dataclass(frozen=True, slots=True)
class PreparedBM25Index:
    action: str
    fingerprint: str | None
    prepared_root: Path | None
    workspace_target: Path = Path("_search") / "bm25"


@dataclass(frozen=True)
class SearchSettings:
    bm25_method: str
    bm25_k1: float
    bm25_b: float
    title_weight: int
    title_path_weight: int
    default_weight: int
    candidate_multiplier: int
    candidate_min: int
    rrf_k: int
    snippet_max_chars: int
    snippet_max_fragments: int
    document_candidates: int = 20
    branch_candidates: int = 30
    direct_leaf_candidates: int = 40
    semantic_leaf_candidates: int = 40
    routed_leaf_candidates: int = 40
    branch_descendant_limit: int = 50
    branch_max_depth: int = 4
    depth_decay: float = 0.85
    document_prior: float = 0.0
    fusion_rrf_k: int = 60
    reranker_provider: str = "none"
    reranker_model: str = ""
    reranker_revision: str = "main"
    reranker_instruction: str = ""
    reranker_max_length: int = 1024
    reranker_batch_size: int = 4
    reranker_dtype: str = "auto"
    reranker_candidates: int = 40

    @classmethod
    def defaults(cls) -> "SearchSettings":
        return cls("lucene", 1.5, 0.75, 3, 2, 1, 5, 50, 60, 1000, 2)

    @classmethod
    def from_config(cls, opt) -> "SearchSettings":
        return cls(
            bm25_method=opt.bm25_method,
            bm25_k1=float(opt.bm25_k1),
            bm25_b=float(opt.bm25_b),
            title_weight=int(opt.search_title_weight),
            title_path_weight=int(opt.search_title_path_weight),
            default_weight=int(opt.search_default_weight),
            candidate_multiplier=int(opt.search_candidate_multiplier),
            candidate_min=int(opt.search_candidate_min),
            rrf_k=int(opt.search_rrf_k),
            snippet_max_chars=int(opt.search_snippet_max_chars),
            snippet_max_fragments=int(opt.search_snippet_max_fragments),
            document_candidates=int(getattr(opt, "search_document_candidates", 20)),
            branch_candidates=int(getattr(opt, "search_branch_candidates", 30)),
            direct_leaf_candidates=int(
                getattr(opt, "search_direct_leaf_candidates", 40)
            ),
            semantic_leaf_candidates=int(
                getattr(opt, "search_semantic_leaf_candidates", 40)
            ),
            routed_leaf_candidates=int(
                getattr(opt, "search_routed_leaf_candidates", 40)
            ),
            branch_descendant_limit=int(
                getattr(opt, "search_branch_descendant_limit", 50)
            ),
            branch_max_depth=int(getattr(opt, "search_branch_max_depth", 4)),
            depth_decay=float(getattr(opt, "search_depth_decay", 0.85)),
            document_prior=float(getattr(opt, "search_document_prior", 0.0)),
            fusion_rrf_k=int(getattr(opt, "search_fusion_rrf_k", 60)),
            reranker_provider=str(getattr(opt, "reranker_provider", "none")),
            reranker_model=str(getattr(opt, "reranker_model", "")),
            reranker_revision=str(getattr(opt, "reranker_revision", "main")),
            reranker_instruction=str(getattr(opt, "reranker_instruction", "")),
            reranker_max_length=int(getattr(opt, "reranker_max_length", 1024)),
            reranker_batch_size=int(getattr(opt, "reranker_batch_size", 4)),
            reranker_dtype=str(getattr(opt, "reranker_dtype", "auto")),
            reranker_candidates=int(getattr(opt, "reranker_candidates", 40)),
        )


def _bm25s_version() -> str:
    return importlib.metadata.version("bm25s")


class BM25SBackend:
    def __init__(self, settings: SearchSettings, retriever=None):
        self.settings = settings
        self.retriever = retriever or bm25s.BM25(
            method=settings.bm25_method,
            k1=settings.bm25_k1,
            b=settings.bm25_b,
            backend="numpy",
        )
        self._corpus_size = self._retriever_corpus_size()

    @property
    def fingerprint(self) -> str:
        return (
            f"bm25s={_bm25s_version()};method={self.settings.bm25_method};"
            f"k1={self.settings.bm25_k1};b={self.settings.bm25_b};"
            "backend=numpy"
        )

    def _retriever_corpus_size(self) -> int:
        scores = getattr(self.retriever, "scores", None)
        if isinstance(scores, dict):
            return int(scores.get("num_docs", 0))
        return 0

    def build(self, tokenized_corpus: list[list[str]]) -> None:
        self.retriever.index(tokenized_corpus, show_progress=False)
        self._corpus_size = len(tokenized_corpus)

    def search(self, query_tokens: list[str], top_k: int) -> list[BM25Hit]:
        if (
            self._corpus_size == 0
            or not query_tokens
            or isinstance(top_k, bool)
            or not isinstance(top_k, int)
            or top_k <= 0
        ):
            return []
        result = self.retriever.retrieve(
            [query_tokens],
            k=min(top_k, self._corpus_size),
            show_progress=False,
        )
        row_ids = result.documents.tolist()
        scores = result.scores.tolist()
        if row_ids and isinstance(row_ids[0], list):
            row_ids = row_ids[0]
        if scores and isinstance(scores[0], list):
            scores = scores[0]
        hits = [
            BM25Hit(row_id=int(row_id), score=float(score))
            for row_id, score in zip(row_ids, scores)
            if (
                not isinstance(row_id, bool)
                and isinstance(row_id, (int, float))
                and int(row_id) == row_id
                and 0 <= int(row_id) < self._corpus_size
            )
        ]
        return sorted(hits, key=lambda hit: (-hit.score, hit.row_id))

    def save(self, path: Path) -> None:
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        self.retriever.save(path, show_progress=False)

    @classmethod
    def load(cls, path: Path) -> "BM25SBackend":
        retriever = bm25s.BM25.load(Path(path), load_corpus=False)
        settings = replace(
            SearchSettings.defaults(),
            bm25_method=retriever.method,
            bm25_k1=float(retriever.k1),
            bm25_b=float(retriever.b),
        )
        return cls(settings, retriever=retriever)


def _json_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256{hashlib.sha256(encoded).hexdigest()}"


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return " ".join(f"{key} {value[key]}" for key in sorted(value))
    if isinstance(value, (list, tuple)):
        return "\n".join(_text(item) for item in value)
    return str(value)


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _reciprocal_rank(rank: int | None, k: int) -> float:
    return 0.0 if rank is None else 1.0 / (k + rank)


def _window_spans(text: str) -> list[tuple[int, int]]:
    """Return deterministic paragraph, line, and sentence source windows."""
    if not text:
        return []
    spans: set[tuple[int, int]] = set()
    for paragraph in re.finditer(r"[^\n]*(?:\n(?!\s*\n)[^\n]*)*", text):
        start, end = paragraph.span()
        if start == end or not text[start:end].strip():
            continue
        spans.add((start, end))
        for line in re.finditer(r"[^\n]+", text[start:end]):
            line_start = start + line.start()
            line_end = start + line.end()
            if text[line_start:line_end].strip():
                spans.add((line_start, line_end))
                for sentence in re.finditer(
                    r".*?(?:[。！？]+|[.!?]+(?=\s|$)|$)",
                    text[line_start:line_end],
                    re.S,
                ):
                    sentence_start = line_start + sentence.start()
                    sentence_end = line_start + sentence.end()
                    if (
                        sentence_start < sentence_end
                        and text[sentence_start:sentence_end].strip()
                    ):
                        spans.add((sentence_start, sentence_end))
    return sorted(spans, key=lambda span: (span[0], span[1] - span[0]))


def _is_hangul_leading_jamo(character: str) -> bool:
    codepoint = ord(character)
    return 0x1100 <= codepoint <= 0x1112


def _is_hangul_vowel_jamo(character: str) -> bool:
    codepoint = ord(character)
    return 0x1161 <= codepoint <= 0x1175


def _is_hangul_trailing_jamo(character: str) -> bool:
    codepoint = ord(character)
    return 0x11A8 <= codepoint <= 0x11C2


def _normalization_segment_end(text: str, start: int) -> int:
    end = start + 1
    if (
        _is_hangul_leading_jamo(text[start])
        and end < len(text)
        and _is_hangul_vowel_jamo(text[end])
    ):
        end += 1
        if end < len(text) and _is_hangul_trailing_jamo(text[end]):
            end += 1

    while end < len(text) and unicodedata.combining(text[end]) != 0:
        end += 1
    return end


def _common_prefix_length(left: str, right: str) -> int:
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index


def _prefix_normalized_source_offsets(
    text: str,
) -> tuple[str, list[int], list[int]]:
    normalized = ""
    source_starts: list[int] = []
    source_ends: list[int] = []
    for source_index in range(len(text)):
        next_normalized = normalize_search_text(text[: source_index + 1])
        stable_prefix = _common_prefix_length(normalized, next_normalized)
        replaced_starts = source_starts[stable_prefix:]
        del source_starts[stable_prefix:]
        del source_ends[stable_prefix:]
        source_start = min(replaced_starts, default=source_index)
        new_length = len(next_normalized) - stable_prefix
        source_starts.extend([source_start] * new_length)
        source_ends.extend([source_index + 1] * new_length)
        normalized = next_normalized
    return normalized, source_starts, source_ends


def _normalized_source_offsets(
    text: str,
) -> tuple[str, list[int], list[int]]:
    normalized_parts: list[str] = []
    source_starts: list[int] = []
    source_ends: list[int] = []
    source_index = 0
    while source_index < len(text):
        source_end = _normalization_segment_end(text, source_index)
        normalized = normalize_search_text(text[source_index:source_end])
        normalized_parts.append(normalized)
        source_starts.extend([source_index] * len(normalized))
        source_ends.extend([source_end] * len(normalized))
        source_index = source_end
    whole_normalized = normalize_search_text(text)
    normalized_text = "".join(normalized_parts)
    if normalized_text != whole_normalized:
        return _prefix_normalized_source_offsets(text)
    return normalized_text, source_starts, source_ends


def _atomic_json_write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    operation_failed = False
    try:
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(
                value,
                output,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        operation_failed = True
        raise
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            if not operation_failed:
                raise


class WorkspaceSearchIndex:
    def __init__(self, cache_root: Path | None, settings: SearchSettings):
        self.cache_root = Path(cache_root) if cache_root is not None else None
        self.settings = settings
        self.document_rows: list[dict] = []
        self.node_rows: list[dict] = []
        self.document_rows_by_id: dict[int, dict] = {}
        self.node_rows_by_id: dict[int, dict] = {}
        self.document_backend: BM25Backend | None = None
        self.node_backend: BM25Backend | None = None
        self.incremental_backend: IncrementalBM25 | None = None
        self._fingerprint: str | None = None
        self._document_revision_set_cache: str | None = None
        self._node_parent_map_cache: dict[tuple[str, str], str | None] | None = None
        self._searchable_doc_ids_cache: set[str] | None = None

    @property
    def _bm25_root(self) -> Path | None:
        if self.cache_root is None:
            return None
        return self.cache_root / "bm25"

    def close(self) -> None:
        """Release persisted index handles and make this runtime unavailable."""
        backends = (
            self.incremental_backend,
            self.document_backend,
            self.node_backend,
        )
        closed: set[int] = set()
        for backend in backends:
            if backend is None or id(backend) in closed:
                continue
            closed.add(id(backend))
            close = getattr(backend, "close", None)
            if callable(close):
                close()
        self.incremental_backend = None
        self.document_backend = None
        self.node_backend = None
        self.document_rows = []
        self.node_rows = []
        self.document_rows_by_id = {}
        self.node_rows_by_id = {}
        self._fingerprint = None
        self._invalidate_derived_caches()

    def _invalidate_derived_caches(self) -> None:
        self._document_revision_set_cache = None
        self._node_parent_map_cache = None
        self._searchable_doc_ids_cache = None

    def _node_parent_map(self) -> dict[tuple[str, str], str | None]:
        if self._node_parent_map_cache is None:
            self._node_parent_map_cache = {
                (row.get("doc_id", ""), row.get("node_id", "")): row.get("parent_id")
                for row in self.node_rows
            }
        return self._node_parent_map_cache

    def _searchable_doc_ids(self) -> set[str]:
        if self._searchable_doc_ids_cache is None:
            self._searchable_doc_ids_cache = {
                row.get("doc_id", "") for row in self.node_rows
            }
        return self._searchable_doc_ids_cache

    def _rows(self, sidecars: list[dict]) -> tuple[list[dict], list[dict]]:
        ordered = sorted(sidecars, key=lambda sidecar: sidecar["doc_id"])
        documents = []
        nodes = []
        for sidecar in ordered:
            doc_id = sidecar["doc_id"]
            revision = sidecar["document_revision"]
            document = deepcopy(sidecar["document"])
            document["doc_id"] = doc_id
            document["document_revision"] = revision
            documents.append(document)
            for source in sorted(
                sidecar.get("nodes", []), key=lambda item: item["node_id"]
            ):
                node = deepcopy(source)
                node["doc_id"] = doc_id
                node["document_revision"] = revision
                nodes.append(node)
        return documents, nodes

    @staticmethod
    def _document_identity_key(row: dict) -> str:
        return "\x00".join(
            (
                "document",
                str(row.get("doc_id", "")),
                str(row.get("document_revision", "")),
            )
        )

    @staticmethod
    def _node_identity_key(row: dict) -> str:
        return "\x00".join(
            (
                "node",
                str(row.get("doc_id", "")),
                str(row.get("document_revision", "")),
                str(row.get("node_id", "")),
            )
        )

    def _incremental_records(
        self,
        document_rows: list[dict],
        node_rows: list[dict],
    ) -> dict[str, list[IncrementalBM25Record]]:
        return {
            "document": [
                IncrementalBM25Record.create(
                    identity_key=self._document_identity_key(row),
                    sort_key=str(row.get("doc_id", "")),
                    doc_id=str(row.get("doc_id", "")),
                    document_revision=str(row.get("document_revision", "")),
                    node_id=None,
                    tokens=self._document_tokens(row),
                )
                for row in document_rows
            ],
            "node": [
                IncrementalBM25Record.create(
                    identity_key=self._node_identity_key(row),
                    sort_key="\x00".join(
                        (
                            str(row.get("doc_id", "")),
                            str(row.get("node_id", "")),
                        )
                    ),
                    doc_id=str(row.get("doc_id", "")),
                    document_revision=str(row.get("document_revision", "")),
                    node_id=str(row.get("node_id", "")),
                    tokens=self._node_tokens(row),
                )
                for row in node_rows
            ],
        }

    def _set_row_maps(
        self,
        document_rows: list[dict],
        node_rows: list[dict],
        document_identities: dict[int, str],
        node_identities: dict[int, str],
    ) -> None:
        documents_by_identity = {
            self._document_identity_key(row): row for row in document_rows
        }
        nodes_by_identity = {self._node_identity_key(row): row for row in node_rows}
        if set(document_identities.values()) != set(documents_by_identity):
            raise ValueError("document BM25 identities do not match the current corpus")
        if set(node_identities.values()) != set(nodes_by_identity):
            raise ValueError("node BM25 identities do not match the current corpus")
        self.document_rows = document_rows
        self.node_rows = node_rows
        self.document_rows_by_id = {
            record_id: documents_by_identity[identity]
            for record_id, identity in document_identities.items()
        }
        self.node_rows_by_id = {
            record_id: nodes_by_identity[identity]
            for record_id, identity in node_identities.items()
        }
        self._invalidate_derived_caches()

    def _set_incremental_backend(
        self,
        backend: IncrementalBM25,
        document_rows: list[dict],
        node_rows: list[dict],
    ) -> None:
        if (
            self.incremental_backend is not None
            and self.incremental_backend is not backend
        ):
            self.incremental_backend.close()
        self.incremental_backend = backend
        self.document_backend = (
            backend.collection("document") if document_rows else None
        )
        self.node_backend = backend.collection("node") if node_rows else None
        self._set_row_maps(
            document_rows,
            node_rows,
            backend.record_identities("document"),
            backend.record_identities("node"),
        )

    def _set_bm25s_backends(
        self,
        document_backend: BM25SBackend | None,
        node_backend: BM25SBackend | None,
        document_rows: list[dict],
        node_rows: list[dict],
    ) -> None:
        if self.incremental_backend is not None:
            self.incremental_backend.close()
        self.incremental_backend = None
        self.document_backend = document_backend
        self.node_backend = node_backend
        self._set_row_maps(
            document_rows,
            node_rows,
            {
                index: self._document_identity_key(row)
                for index, row in enumerate(document_rows)
            },
            {
                index: self._node_identity_key(row)
                for index, row in enumerate(node_rows)
            },
        )

    def _document_tokens(self, row: dict) -> list[str]:
        fields = {
            "doc_name": _text(row.get("doc_name")),
            "root_titles": _text(row.get("root_titles")),
            "doc_description": _text(row.get("doc_description")),
            "root_summaries": _text(row.get("root_summaries")),
            "visual_types": _text(row.get("visual_types")),
            "visual_pages": _text(row.get("visual_pages")),
        }
        return weighted_tokens(
            fields,
            {
                "doc_name": self.settings.title_weight,
                "root_titles": self.settings.title_path_weight,
                "doc_description": self.settings.default_weight,
                "root_summaries": self.settings.default_weight,
                "visual_types": self.settings.default_weight,
                "visual_pages": self.settings.default_weight,
            },
        )

    def _node_tokens(self, row: dict) -> list[str]:
        fields = {
            "title": _text(row.get("title")),
            "title_path_text": _text(row.get("title_path_text")),
            "summary": _text(row.get("summary")),
            "visual_summary": _text(row.get("visual_summary")),
            "visual_text": _text(row.get("visual_text")),
            "leaf_text": _text(row.get("leaf_text")),
        }
        return weighted_tokens(
            fields,
            {
                "title": self.settings.title_weight,
                "title_path_text": self.settings.title_path_weight,
                "summary": self.settings.default_weight,
                "visual_summary": self.settings.default_weight,
                "visual_text": self.settings.default_weight,
                "leaf_text": self.settings.default_weight,
            },
        )

    def _corpus_fingerprint(
        self,
        sidecars: list[dict],
        document_rows: list[dict],
        node_rows: list[dict],
        backend_fingerprint: str,
    ) -> str:
        payload = {
            "schema_version": INDEX_SCHEMA_VERSION,
            "document_revisions": [
                [sidecar["doc_id"], sidecar["document_revision"]]
                for sidecar in sorted(sidecars, key=lambda item: item["doc_id"])
            ],
            "analyzer": analyzer_fingerprint(),
            "settings": asdict(self.settings),
            "backend": backend_fingerprint,
            "document_rows": [row.get("doc_id") for row in document_rows],
            "node_rows": [
                [row.get("doc_id"), row.get("node_id"), row.get("content_hash")]
                for row in node_rows
            ],
        }
        return _json_hash(payload)

    def _corpus_state(
        self,
        sidecars: list[dict],
    ) -> tuple[list[dict], list[dict], str, dict]:
        document_rows, node_rows = self._rows(sidecars)
        backend_fingerprint = (
            incremental_bm25_fingerprint(
                k1=self.settings.bm25_k1,
                b=self.settings.bm25_b,
            )
            if self.settings.bm25_method == "lucene"
            else BM25SBackend(self.settings).fingerprint
        )
        fingerprint = self._corpus_fingerprint(
            sidecars,
            document_rows,
            node_rows,
            backend_fingerprint,
        )
        return (
            document_rows,
            node_rows,
            fingerprint,
            self._manifest_for(fingerprint),
        )

    def _result(self, action: str, elapsed: float, rebuilt: bool) -> dict:
        return {
            "documents": len(self.document_rows),
            "nodes": len(self.node_rows),
            "fingerprint": self._fingerprint,
            "action": action,
            "elapsed_ms": round(elapsed * 1000, 3),
            "index_rebuilt": rebuilt,
        }

    def _manifest_for(self, fingerprint: str) -> dict:
        if self.settings.bm25_method == "lucene":
            return {
                "schema_version": INDEX_SCHEMA_VERSION,
                "backend": "sqlite-lucene",
                "fingerprint": fingerprint,
                "index": "incremental.sqlite3",
            }
        return {
            "schema_version": INDEX_SCHEMA_VERSION,
            "backend": "bm25s",
            "fingerprint": fingerprint,
            "document_index": f"documents/{fingerprint}",
            "node_index": f"nodes/{fingerprint}",
            "document_rows": "document_rows.json",
            "node_rows": "node_rows.json",
        }

    def _read_manifest(self, expected: dict) -> dict | None:
        root = self._bm25_root
        if root is None:
            return None
        try:
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if manifest != expected:
            return None
        if not _FINGERPRINT_RE.fullmatch(str(manifest.get("fingerprint", ""))):
            return None
        return manifest

    def _read_rows(self, filename: str, fingerprint: str) -> list[dict]:
        root = self._bm25_root
        if root is None:
            raise ValueError("persistent row maps require a cache root")
        value = json.loads((root / filename).read_text(encoding="utf-8"))
        rows = value["fingerprints"][fingerprint]
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("invalid persisted row map")
        return rows

    def _load_persisted(
        self,
        manifest: dict,
        expected_documents: list[dict],
        expected_nodes: list[dict],
        *,
        read_only: bool = False,
    ) -> None:
        root = self._bm25_root
        if root is None:
            raise ValueError("persistent indexes require a cache root")
        incremental_backend = None
        try:
            if manifest.get("backend") == "sqlite-lucene":
                incremental_backend = IncrementalBM25.load(
                    root / manifest["index"],
                    k1=self.settings.bm25_k1,
                    b=self.settings.bm25_b,
                    read_only=read_only,
                )
                incremental_backend.validate(
                    expected_identities={
                        "document": {
                            self._document_identity_key(row)
                            for row in expected_documents
                        },
                        "node": {
                            self._node_identity_key(row) for row in expected_nodes
                        },
                    },
                    corpus_fingerprint=manifest["fingerprint"],
                )
                self._set_incremental_backend(
                    incremental_backend,
                    expected_documents,
                    expected_nodes,
                )
                return
            document_backend = (
                BM25SBackend.load(root / manifest["document_index"])
                if expected_documents
                else None
            )
            node_backend = (
                BM25SBackend.load(root / manifest["node_index"])
                if expected_nodes
                else None
            )
            if document_backend is not None and document_backend._corpus_size != len(
                expected_documents
            ):
                raise ValueError("persisted document index row count mismatch")
            if node_backend is not None and node_backend._corpus_size != len(
                expected_nodes
            ):
                raise ValueError("persisted node index row count mismatch")
        except Exception as exc:
            if incremental_backend is not None:
                incremental_backend.close()
            raise SearchUnavailableError(
                f"Failed to load the persisted search index: {exc}"
            ) from exc
        self._set_bm25s_backends(
            document_backend,
            node_backend,
            expected_documents,
            expected_nodes,
        )

    @staticmethod
    def _registry_rows(rows: list[dict]) -> list[dict]:
        compact_rows = []
        for row in rows:
            compact = {
                "doc_id": row.get("doc_id"),
                "document_revision": row.get("document_revision"),
            }
            if "node_id" in row:
                compact["node_id"] = row.get("node_id")
            if "content_hash" in row:
                compact["content_hash"] = row.get("content_hash")
            compact_rows.append(compact)
        return compact_rows

    def _write_row_registry(
        self, filename: str, fingerprint: str, rows: list[dict]
    ) -> None:
        root = self._bm25_root
        if root is None:
            return
        path = root / filename
        registry = {"fingerprints": {}}
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing.get("fingerprints"), dict):
                registry = existing
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
        registry["fingerprints"][fingerprint] = self._registry_rows(rows)
        _atomic_json_write(path, registry)

    def _persist_backend(
        self,
        backend: BM25SBackend,
        path: Path,
        replace_existing: bool = False,
    ) -> None:
        if not path.exists():
            backend.save(path)
            return
        if not replace_existing:
            try:
                BM25SBackend.load(path)
                return
            except Exception:
                pass

        suffix = uuid.uuid4().hex
        staging = path.with_name(f"{path.name}.staging-{suffix}")
        backup = path.with_name(f"{path.name}.invalid-{suffix}")
        backend.save(staging)
        os.replace(path, backup)
        try:
            os.replace(staging, path)
        except BaseException:
            os.replace(backup, path)
            raise

    def _compact_row_registries(
        self,
        fingerprint: str,
        document_rows: list[dict],
        node_rows: list[dict],
    ) -> None:
        root = self._bm25_root
        if root is None:
            return
        for filename, rows in (
            ("document_rows.json", document_rows),
            ("node_rows.json", node_rows),
        ):
            try:
                _atomic_json_write(
                    root / filename,
                    {"fingerprints": {fingerprint: self._registry_rows(rows)}},
                )
            except Exception:
                # The manifest already points at a usable fingerprint. Retain
                # the rollback registry and retry compaction on a later load.
                pass

    def _persist(
        self,
        fingerprint: str,
        manifest: dict,
        document_backend: BM25SBackend | None,
        node_backend: BM25SBackend | None,
        document_rows: list[dict],
        node_rows: list[dict],
        replace_existing: bool,
    ) -> None:
        root = self._bm25_root
        if root is None:
            return
        try:
            root.mkdir(parents=True, exist_ok=True)
            document_path = root / manifest["document_index"]
            node_path = root / manifest["node_index"]
            self._write_row_registry(
                manifest["document_rows"], fingerprint, document_rows
            )
            self._write_row_registry(manifest["node_rows"], fingerprint, node_rows)
            if document_backend is not None:
                self._persist_backend(
                    document_backend,
                    document_path,
                    replace_existing=replace_existing,
                )
            if node_backend is not None:
                self._persist_backend(
                    node_backend,
                    node_path,
                    replace_existing=replace_existing,
                )
            _atomic_json_write(root / "manifest.json", manifest)
        except Exception as exc:
            raise SearchUnavailableError(
                f"Failed to publish the search index: {exc}"
            ) from exc

        self._compact_row_registries(fingerprint, document_rows, node_rows)

        for collection, active in (
            ("documents", document_path),
            ("nodes", node_path),
        ):
            collection_root = root / collection
            if not collection_root.is_dir():
                continue
            for child in collection_root.iterdir():
                if child != active and child.is_dir():
                    try:
                        shutil.rmtree(child)
                    except OSError:
                        pass

    def _persist_incremental(
        self,
        fingerprint: str,
        manifest: dict,
        backend: IncrementalBM25,
    ) -> None:
        root = self._bm25_root
        if root is None:
            return
        root.mkdir(parents=True, exist_ok=True)
        index_path = root / manifest["index"]
        suffix = uuid.uuid4().hex
        staging = root / f".{index_path.name}.staging-{suffix}"
        backup = root / f".{index_path.name}.backup-{suffix}"
        manifest_path = root / "manifest.json"
        replaced_existing = False
        closed_live_backend = False
        try:
            backend.save(staging)
            staged_backend = IncrementalBM25.load(
                staging,
                k1=self.settings.bm25_k1,
                b=self.settings.bm25_b,
            )
            try:
                staged_backend.validate(corpus_fingerprint=fingerprint)
            finally:
                staged_backend.close()
            if self.incremental_backend is not None:
                self.incremental_backend.close()
                self.incremental_backend = None
                closed_live_backend = True
            if index_path.exists():
                os.replace(index_path, backup)
                replaced_existing = True
            os.replace(staging, index_path)
            try:
                _atomic_json_write(manifest_path, manifest)
            except BaseException:
                index_path.unlink(missing_ok=True)
                if replaced_existing:
                    os.replace(backup, index_path)
                    replaced_existing = False
                raise
        except Exception as exc:
            if replaced_existing and backup.exists():
                index_path.unlink(missing_ok=True)
                os.replace(backup, index_path)
            if (
                closed_live_backend
                and self._fingerprint is not None
                and index_path.is_file()
            ):
                try:
                    restored = IncrementalBM25.load(
                        index_path,
                        k1=self.settings.bm25_k1,
                        b=self.settings.bm25_b,
                    )
                    restored.validate(
                        expected_identities={
                            "document": {
                                self._document_identity_key(row)
                                for row in self.document_rows
                            },
                            "node": {
                                self._node_identity_key(row) for row in self.node_rows
                            },
                        },
                        corpus_fingerprint=self._fingerprint,
                    )
                    self._set_incremental_backend(
                        restored,
                        self.document_rows,
                        self.node_rows,
                    )
                except Exception:
                    pass
            raise SearchUnavailableError(
                f"Failed to publish the search index: {exc}"
            ) from exc
        finally:
            staging.unlink(missing_ok=True)
        backup.unlink(missing_ok=True)

    @staticmethod
    def _sidecars_after_delta(sidecars: list[dict], delta) -> list[dict]:
        current = {
            sidecar["doc_id"]: thaw_json(sidecar, "sidecar") for sidecar in sidecars
        }
        action = getattr(delta, "action", None)
        doc_id = getattr(delta, "doc_id", None)
        if action in {"add", "update"}:
            sidecar = getattr(delta, "sidecar", None)
            if not isinstance(sidecar, Mapping) or sidecar.get("doc_id") != doc_id:
                raise ValueError("document delta does not contain a matching sidecar")
            current[doc_id] = thaw_json(sidecar, "sidecar")
        elif action == "delete":
            current.pop(doc_id, None)
        else:
            raise ValueError("unsupported document delta action")
        return [current[key] for key in sorted(current)]

    def prepare_document_delta(
        self,
        current_sidecars: list[dict],
        delta,
        staging_root: str | Path,
    ) -> PreparedBM25Index:
        """Prepare a complete BM25 directory without mutating the workspace."""
        live_root = self._bm25_root
        has_existing_index = (
            live_root is not None and live_root.is_dir() and any(live_root.iterdir())
        )
        if not has_existing_index:
            return PreparedBM25Index(
                action="deferred",
                fingerprint=None,
                prepared_root=None,
            )

        next_sidecars = self._sidecars_after_delta(current_sidecars, delta)
        (
            current_documents,
            current_nodes,
            current_fingerprint,
            current_manifest,
        ) = self._corpus_state(current_sidecars)
        (
            next_documents,
            next_nodes,
            next_fingerprint,
            next_manifest,
        ) = self._corpus_state(next_sidecars)
        staged_cache_root = Path(staging_root) / "prepared" / "_search"
        staged_bm25_root = staged_cache_root / "bm25"
        shutil.rmtree(staged_bm25_root, ignore_errors=True)
        staged_bm25_root.mkdir(parents=True, exist_ok=True)

        incremental_failure: Exception | None = None
        if self.settings.bm25_method == "lucene":
            live_backend = None
            staged_backend = None
            try:
                persisted = self._read_manifest(current_manifest)
                if persisted is None or persisted.get("backend") != "sqlite-lucene":
                    raise IncrementalBM25Error(
                        "the current BM25 index is not an incremental SQLite index"
                    )
                live_backend = IncrementalBM25.load(
                    live_root / persisted["index"],
                    k1=self.settings.bm25_k1,
                    b=self.settings.bm25_b,
                )
                live_backend.validate(
                    expected_identities={
                        "document": {
                            self._document_identity_key(row)
                            for row in current_documents
                        },
                        "node": {self._node_identity_key(row) for row in current_nodes},
                    },
                    corpus_fingerprint=current_fingerprint,
                )
                staged_path = staged_bm25_root / next_manifest["index"]
                live_backend.save(staged_path)
                staged_backend = IncrementalBM25.load(
                    staged_path,
                    k1=self.settings.bm25_k1,
                    b=self.settings.bm25_b,
                )
                changed_doc_id = getattr(delta, "doc_id")
                changed_documents = [
                    row for row in next_documents if row.get("doc_id") == changed_doc_id
                ]
                changed_nodes = [
                    row for row in next_nodes if row.get("doc_id") == changed_doc_id
                ]
                staged_backend.replace_document(
                    changed_doc_id,
                    self._incremental_records(
                        changed_documents,
                        changed_nodes,
                    ),
                    corpus_fingerprint=next_fingerprint,
                )
                staged_backend.validate(
                    expected_identities={
                        "document": {
                            self._document_identity_key(row) for row in next_documents
                        },
                        "node": {self._node_identity_key(row) for row in next_nodes},
                    },
                    corpus_fingerprint=next_fingerprint,
                )
                _atomic_json_write(
                    staged_bm25_root / "manifest.json",
                    next_manifest,
                )
                return PreparedBM25Index(
                    action="updated",
                    fingerprint=next_fingerprint,
                    prepared_root=staged_bm25_root,
                )
            except Exception as exc:
                incremental_failure = exc
                if staged_backend is not None:
                    staged_backend.close()
                    staged_backend = None
                if live_backend is not None:
                    live_backend.close()
                    live_backend = None
                shutil.rmtree(staged_bm25_root, ignore_errors=True)
            finally:
                if staged_backend is not None:
                    staged_backend.close()
                if live_backend is not None:
                    live_backend.close()

        try:
            rebuilt = WorkspaceSearchIndex(staged_cache_root, self.settings)
            result = rebuilt.ensure_ready(next_sidecars, force_rebuild=True)
        except Exception as exc:
            shutil.rmtree(staged_bm25_root, ignore_errors=True)
            detail = (
                f"; incremental update failed first: {incremental_failure}"
                if incremental_failure
                else ""
            )
            raise SearchUnavailableError(
                f"Failed to prepare the BM25 index: {exc}{detail}"
            ) from exc
        return PreparedBM25Index(
            action="rebuilt",
            fingerprint=result["fingerprint"],
            prepared_root=staged_bm25_root,
        )

    def ensure_ready(self, sidecars: list[dict], force_rebuild: bool = False) -> dict:
        started = time.perf_counter()
        (
            document_rows,
            node_rows,
            fingerprint,
            manifest,
        ) = self._corpus_state(sidecars)

        if not force_rebuild and self._fingerprint == fingerprint:
            return self._result(
                "already_ready", time.perf_counter() - started, rebuilt=False
            )

        if not force_rebuild and self._read_manifest(manifest) is not None:
            try:
                self._load_persisted(manifest, document_rows, node_rows)
            except SearchUnavailableError:
                pass
            else:
                self._fingerprint = fingerprint
                if self.settings.bm25_method != "lucene":
                    self._compact_row_registries(fingerprint, document_rows, node_rows)
                return self._result(
                    "loaded", time.perf_counter() - started, rebuilt=False
                )

        try:
            if self.settings.bm25_method == "lucene":
                incremental_backend = IncrementalBM25(
                    None,
                    k1=self.settings.bm25_k1,
                    b=self.settings.bm25_b,
                )
                incremental_backend.build(
                    self._incremental_records(document_rows, node_rows),
                    corpus_fingerprint=fingerprint,
                )
                self._persist_incremental(
                    fingerprint,
                    manifest,
                    incremental_backend,
                )
                self._set_incremental_backend(
                    incremental_backend,
                    document_rows,
                    node_rows,
                )
                self._fingerprint = fingerprint
                return self._result(
                    "rebuilt", time.perf_counter() - started, rebuilt=True
                )
            document_backend = BM25SBackend(self.settings) if document_rows else None
            node_backend = BM25SBackend(self.settings) if node_rows else None
            if document_backend is not None:
                document_backend.build(
                    [self._document_tokens(row) for row in document_rows]
                )
            if node_backend is not None:
                node_backend.build([self._node_tokens(row) for row in node_rows])
        except Exception as exc:
            raise SearchUnavailableError(
                f"Failed to build the search index: {exc}"
            ) from exc

        self._persist(
            fingerprint,
            manifest,
            document_backend,
            node_backend,
            document_rows,
            node_rows,
            replace_existing=force_rebuild,
        )
        self._set_bm25s_backends(
            document_backend,
            node_backend,
            document_rows,
            node_rows,
        )
        self._fingerprint = fingerprint
        return self._result("rebuilt", time.perf_counter() - started, rebuilt=True)

    def load_existing(self, sidecars: list[dict]) -> dict:
        """Load a published BM25 snapshot without rebuilding or writing it.

        Runtime refreshes must fail closed when the published snapshot is
        stale or corrupt.  ``ensure_ready`` remains the explicit preparation
        API and may rebuild a staging tree; this method is deliberately
        read-only for live workspace loading.
        """

        started = time.perf_counter()
        if not isinstance(sidecars, list):
            raise TypeError("sidecars must be a list")
        document_rows, node_rows, fingerprint, manifest = self._corpus_state(sidecars)
        if self._fingerprint == fingerprint:
            return self._result(
                "already_ready", time.perf_counter() - started, rebuilt=False
            )
        persisted = self._read_manifest(manifest)
        if persisted is None:
            raise SearchUnavailableError(
                "Published BM25 index is missing or does not match the workspace."
            )
        try:
            self._load_persisted(
                persisted,
                document_rows,
                node_rows,
                read_only=True,
            )
        except Exception as exc:
            raise SearchUnavailableError(
                f"Failed to load the published search index: {exc}"
            ) from exc
        self._fingerprint = fingerprint
        return self._result("loaded", time.perf_counter() - started, rebuilt=False)

    def _document_revision_set(self) -> str:
        if self._document_revision_set_cache is None:
            pairs = sorted(
                (row.get("doc_id", ""), row.get("document_revision", ""))
                for row in self.document_rows
            )
            self._document_revision_set_cache = _canonical_hash(pairs)
        return self._document_revision_set_cache

    @staticmethod
    def _query_tokens(query: str) -> list[str]:
        return token_values(query)

    def _field_matches(self, row: dict, query_tokens: list[str]) -> list[str]:
        query_set = set(query_tokens)
        if not query_set:
            return []
        fields = (
            ("title", row.get("title")),
            ("title_path", row.get("title_path_text", row.get("title_path"))),
            ("summary", row.get("summary")),
            (
                "visual",
                " ".join(
                    part
                    for part in (
                        _text(row.get("visual_summary")),
                        _text(row.get("visual_text")),
                    )
                    if part
                ),
            ),
            ("leaf_text", row.get("leaf_text")),
        )
        return [
            name
            for name, value in fields
            if query_set.intersection(token_values(value))
        ]

    def _candidate_hits(
        self,
        query_tokens: list[str],
        top_k: int,
        doc_ids: set[str] | None,
        max_per_document: int | None,
    ) -> list[tuple[dict, BM25Hit, int, list[str]]]:
        if self.node_backend is None or not query_tokens or top_k <= 0:
            return []
        corpus_size = len(self.node_rows)
        candidate_count = min(
            corpus_size,
            max(
                top_k * self.settings.candidate_multiplier, self.settings.candidate_min
            ),
        )
        selected: list[tuple[dict, BM25Hit, int, list[str]]] = []
        while True:
            raw_hits = self.node_backend.search(query_tokens, candidate_count)
            ranked: list[tuple[dict, BM25Hit]] = []
            for hit in raw_hits:
                row = self.node_rows_by_id.get(hit.row_id)
                if row is None or hit.score <= 0:
                    continue
                ranked.append((row, hit))
            ranked.sort(
                key=lambda item: (
                    -item[1].score,
                    item[0].get("doc_id", ""),
                    item[0].get("node_id", ""),
                )
            )
            selected = self._collapse_ranked_nodes(ranked, doc_ids, max_per_document)
            if len(selected) >= top_k or candidate_count >= corpus_size:
                break
            candidate_count = min(corpus_size, candidate_count * 2)
        return selected[:top_k]

    @staticmethod
    def _related(a: dict, b: dict, parents: dict[tuple[str, str], str | None]) -> bool:
        if a.get("doc_id") != b.get("doc_id"):
            return False

        def is_ancestor(ancestor: dict, descendant: dict) -> bool:
            current = parents.get(
                (descendant.get("doc_id", ""), descendant.get("node_id", ""))
            )
            seen: set[str] = set()
            while current is not None and current not in seen:
                if current == ancestor.get("node_id"):
                    return True
                seen.add(current)
                current = parents.get((descendant.get("doc_id", ""), current))
            return False

        return is_ancestor(a, b) or is_ancestor(b, a)

    def _collapse_ranked_nodes(
        self,
        ranked: list[tuple[dict, BM25Hit]],
        doc_ids: set[str] | None,
        max_per_document: int | None,
    ) -> list[tuple[dict, BM25Hit, int, list[str]]]:
        parents = self._node_parent_map()
        accepted: list[tuple[dict, BM25Hit, int, list[str]]] = []
        per_doc: dict[str, int] = {}
        for raw_rank, (row, hit) in enumerate(ranked, 1):
            doc_id = row.get("doc_id", "")
            if doc_ids is not None and doc_id not in doc_ids:
                continue
            related_index = next(
                (
                    index
                    for index, (representative, _, _, _) in enumerate(accepted)
                    if self._related(representative, row, parents)
                ),
                None,
            )
            if related_index is not None:
                representative, representative_hit, representative_rank, related_ids = (
                    accepted[related_index]
                )
                replace_representative = hit.score > representative_hit.score or (
                    hit.score == representative_hit.score
                    and int(row.get("depth", 0)) > int(representative.get("depth", 0))
                )
                if replace_representative:
                    related_ids = related_ids + [representative.get("node_id", "")]
                    accepted[related_index] = (
                        row,
                        hit,
                        min(representative_rank, raw_rank),
                        related_ids,
                    )
                else:
                    related_ids.append(row.get("node_id", ""))
                continue
            if (
                max_per_document is not None
                and per_doc.get(doc_id, 0) >= max_per_document
            ):
                continue
            per_doc[doc_id] = per_doc.get(doc_id, 0) + 1
            accepted.append((row, hit, raw_rank, []))
        accepted.sort(
            key=lambda item: (
                -item[1].score,
                item[0].get("doc_id", ""),
                item[0].get("node_id", ""),
            )
        )
        return accepted

    def _node_result(
        self,
        row: dict,
        hit: BM25Hit,
        rank: int,
        query_tokens: list[str],
        related_node_ids: list[str],
    ) -> dict:
        result = {
            "doc_id": row.get("doc_id"),
            "doc_name": row.get("doc_name", ""),
            "document_revision": row.get("document_revision"),
            "node_id": row.get("node_id"),
            "title_path": deepcopy(row.get("title_path", [])),
            "title": row.get("title", ""),
            "summary": row.get("summary", ""),
            "visual_summary": row.get("visual_summary", ""),
            "visual_refs": deepcopy(row.get("visual_refs", [])),
            "related_node_ids": sorted(set(related_node_ids)),
            "evidence_snippets": self._snippets(row, query_tokens),
            "more_content_available": bool(
                row.get("leaf_text") or row.get("visual_text")
            ),
            "retrieval": {
                "bm25_rank": rank,
                "bm25_score": hit.score,
                "matched_fields": self._field_matches(row, query_tokens),
            },
        }
        for key in ("start_index", "end_index", "line_start", "line_end"):
            if key in row:
                result[key] = row[key]
        return result

    def _snippets(self, row: dict, query_tokens: list[str]) -> list[dict]:
        if not query_tokens:
            return []
        query_set = set(query_tokens)
        candidates: list[tuple[float, float, int, int, tuple]] = []
        for segment_index, segment in enumerate(row.get("leaf_segments", []) or []):
            text = _text(segment.get("text"))
            if not text:
                continue
            if not query_set.intersection(token_values(text)):
                continue
            for start, end in _window_spans(text):
                window_tokens = analyze(text[start:end])
                matched = {
                    token.value for token in window_tokens if token.value in query_set
                }
                if not matched:
                    continue
                matched_tokens = [
                    token for token in window_tokens if token.value in query_set
                ]
                distances = [
                    abs(left.start - right.start)
                    for left in matched_tokens
                    for right in matched_tokens
                    if left is not right
                ]
                distance = min(distances) if distances else 0
                coverage = len(matched) / max(1, len(query_set))
                density = len(matched) / max(1, len(window_tokens))
                candidates.append(
                    (
                        coverage,
                        density,
                        distance,
                        len(candidates),
                        (segment_index, segment, start, end, matched),
                    )
                )
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2], item[3]))
        selected: list[dict] = []
        used_ranges: list[tuple[str, int, int]] = []
        total_chars = 0
        for _, _, _, _, payload in candidates:
            segment_index, segment, start, end, matched = payload
            source_key = str(segment_index)
            if any(
                source_key == key and not (end <= other_start or start >= other_end)
                for key, other_start, other_end in used_ranges
            ):
                continue
            segment_text = _text(segment.get("text"))
            window_text = segment_text[start:end]
            leading = len(window_text) - len(window_text.lstrip())
            trailing = len(window_text) - len(window_text.rstrip())
            start += leading
            end -= trailing
            snippet_text = segment_text[start:end]
            if not snippet_text:
                continue
            remaining = self.settings.snippet_max_chars - total_chars
            if remaining <= 0:
                break
            truncated = len(snippet_text) > self.settings.snippet_max_chars
            if len(snippet_text) > remaining and not truncated:
                continue
            if truncated:
                target_length = min(remaining, self.settings.snippet_max_chars)
                normalized_text, source_starts, source_ends = (
                    _normalized_source_offsets(snippet_text)
                )
                matching_tokens = [
                    token
                    for token in analyze(normalized_text)
                    if token.value in query_set
                ]
                if not matching_tokens:
                    continue
                match = matching_tokens[0]
                if (
                    match.start >= len(source_starts)
                    or match.end <= match.start
                    or match.end > len(source_ends)
                ):
                    continue
                match_start = source_starts[match.start]
                match_end = source_ends[match.end - 1]
                if match_end - match_start > target_length:
                    continue
                cut_start = max(
                    0,
                    match_start - (target_length - (match_end - match_start)) // 2,
                )
                cut_start = min(cut_start, len(snippet_text) - target_length)
                start += cut_start
                end = start + target_length
                snippet_text = segment_text[start:end]
                matched = query_set.intersection(token_values(snippet_text))
                if not matched:
                    continue
            source_offset = int(segment.get("char_start", 0)) + start
            snippet = {
                "text": snippet_text,
                "char_start": source_offset,
                "char_end": source_offset + len(snippet_text),
                "matched_terms": sorted(matched),
                "truncated": truncated,
                "more_content_available": (
                    truncated or start > 0 or end < len(segment_text)
                ),
            }
            for key in ("page", "line_start", "line_end"):
                if key in segment:
                    snippet[key] = segment[key]
            selected.append(snippet)
            used_ranges.append((source_key, start, end))
            total_chars += len(snippet_text)
            if len(selected) >= self.settings.snippet_max_fragments:
                break
        selected.sort(
            key=lambda item: (
                item.get("page", item.get("line_start", 0)),
                item["char_start"],
            )
        )
        return selected

    def _direct_document_hits(
        self, query_tokens: list[str]
    ) -> list[tuple[dict, BM25Hit, int]]:
        if self.document_backend is None or not query_tokens:
            return []
        hits = self.document_backend.search(query_tokens, len(self.document_rows))
        ranked = [
            (self.document_rows_by_id[hit.row_id], hit)
            for hit in hits
            if hit.row_id in self.document_rows_by_id and hit.score > 0
        ]
        ranked.sort(key=lambda item: (-item[1].score, item[0].get("doc_id", "")))
        return [(row, hit, rank) for rank, (row, hit) in enumerate(ranked, 1)]

    def _aggregate_documents(
        self,
        direct_hits: list[tuple[dict, BM25Hit, int]],
        node_results: list[tuple[dict, BM25Hit, int]],
    ) -> list[dict]:
        direct_by_doc = {row.get("doc_id"): rank for row, _, rank in direct_hits}
        node_by_doc: dict[str, list[tuple[int, str]]] = {}
        for row, _, rank in node_results:
            node_by_doc.setdefault(row.get("doc_id"), []).append(
                (rank, row.get("node_id", ""))
            )
        rows_by_doc = {row.get("doc_id"): row for row in self.document_rows}
        doc_ids = set(direct_by_doc) | set(node_by_doc)
        aggregates = []
        for doc_id in doc_ids:
            row = rows_by_doc.get(doc_id, {})
            best_node = min(node_by_doc.get(doc_id, []), default=(None, ""))
            document_rank = direct_by_doc.get(doc_id)
            score = _reciprocal_rank(
                document_rank, self.settings.rrf_k
            ) + _reciprocal_rank(best_node[0], self.settings.rrf_k)
            aggregates.append(
                {
                    "doc_id": doc_id,
                    "doc_name": row.get("doc_name", ""),
                    "document_revision": row.get("document_revision"),
                    "document_bm25_rank": document_rank,
                    "best_node_rank": best_node[0],
                    "matched_node_ids": [
                        node_id for _, node_id in sorted(node_by_doc.get(doc_id, []))
                    ],
                    "_score": score,
                }
            )
        aggregates.sort(key=lambda item: (-item["_score"], item["doc_id"]))
        for rank, item in enumerate(aggregates, 1):
            item["rank"] = rank
            item.pop("_score", None)
        return aggregates

    def _diagnostics(self, allowed: set[str] | None = None) -> dict:
        indexed_doc_ids = {row.get("doc_id", "") for row in self.document_rows}
        searchable_doc_ids = self._searchable_doc_ids()
        diagnostics = {
            "searchable_documents": len(self.document_rows),
            "excluded_documents": len(indexed_doc_ids - searchable_doc_ids),
        }
        if allowed is not None:
            diagnostics["scope_filtered_documents"] = len(indexed_doc_ids - allowed)
        return diagnostics

    def search_nodes(
        self,
        query: str,
        top_k: int,
        doc_ids: list[str] | None = None,
        max_per_document: int | None = None,
    ) -> dict:
        if self._fingerprint is None:
            raise SearchUnavailableError("The search index is not ready.")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        if max_per_document is not None and (
            isinstance(max_per_document, bool)
            or not isinstance(max_per_document, int)
            or max_per_document <= 0
        ):
            raise ValueError("max_per_document must be a positive integer")
        if not self.node_rows:
            return {
                "query": query,
                "mode_used": "bm25",
                "document_revision_set": self._document_revision_set(),
                "documents": [],
                "results": [],
                "diagnostics": self._diagnostics(),
            }
        query_tokens = self._query_tokens(query)
        allowed = set(doc_ids) if doc_ids is not None else None
        candidates = self._candidate_hits(
            query_tokens,
            top_k,
            allowed,
            max_per_document,
        )
        node_results = [(row, hit, rank) for row, hit, rank, _ in candidates]
        direct_hits = self._direct_document_hits(query_tokens)
        if allowed is not None:
            direct_hits = [
                item for item in direct_hits if item[0].get("doc_id") in allowed
            ]
        result_rows = [
            self._node_result(row, hit, rank, query_tokens, related_ids)
            for (row, hit, rank), (_, _, _, related_ids) in zip(
                node_results, candidates
            )
        ]
        return {
            "query": query,
            "mode_used": "bm25",
            "document_revision_set": self._document_revision_set(),
            "documents": self._aggregate_documents(direct_hits, node_results),
            "results": result_rows,
            "diagnostics": self._diagnostics(allowed),
        }

    def search_documents(self, query: str, top_k: int) -> dict:
        if self._fingerprint is None:
            raise SearchUnavailableError("The search index is not ready.")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        query_tokens = self._query_tokens(query)
        direct_hits = self._direct_document_hits(query_tokens)
        candidate_count = min(
            len(self.node_rows),
            max(top_k * self.settings.candidate_multiplier, top_k),
        )
        node_results = [
            (row, hit, rank)
            for row, hit, rank, _ in self._candidate_hits(
                query_tokens,
                candidate_count,
                None,
                None,
            )
        ]
        documents = self._aggregate_documents(direct_hits, node_results)[:top_k]
        return {
            "query": query,
            "mode_used": "bm25",
            "document_revision_set": self._document_revision_set(),
            "documents": documents,
            "results": [],
            "diagnostics": self._diagnostics(),
        }

    def search_identity_hits(
        self,
        query: str,
        levels: tuple[str, ...] = ("document", "section", "node"),
        doc_ids: list[str] | None = None,
        max_per_document: int | None = None,
    ) -> dict[str, list[dict]]:
        """Return BM25 ranks without exposing the historical rich result rows.

        Stage 2D uses this method as a lexical channel.  It deliberately keeps
        the score and row details internal to the search module; the candidate
        facade projects the result to identity-only records.
        """
        if self._fingerprint is None:
            raise SearchUnavailableError("The search index is not ready.")
        unknown_levels = set(levels) - {"document", "section", "node"}
        if unknown_levels:
            raise ValueError(f"unknown search levels: {sorted(unknown_levels)}")
        query_tokens = self._query_tokens(query)
        allowed = set(doc_ids) if doc_ids is not None else None
        result: dict[str, list[dict]] = {
            "document": [],
            "section": [],
            "node": [],
        }

        # Identity retrieval must preserve every matching row.  The historical
        # rich-result path collapses ancestors and descendants for readability,
        # but doing that here would silently remove valid node and section
        # candidates before cross-channel fusion.
        raw_node_hits = (
            self.node_backend.search(query_tokens, len(self.node_rows))
            if self.node_backend is not None and query_tokens
            else []
        )
        raw_ranked_nodes = []
        for hit in raw_node_hits:
            row = self.node_rows_by_id.get(hit.row_id)
            if (
                row is not None
                and hit.score > 0
                and (allowed is None or row["doc_id"] in allowed)
            ):
                raw_ranked_nodes.append((row, hit))
        raw_ranked_nodes.sort(
            key=lambda item: (
                -item[1].score,
                item[0].get("doc_id", ""),
                item[0].get("node_id", ""),
            )
        )

        ranked_nodes = []
        ranked_sections = []
        for row, hit in raw_ranked_nodes:
            identity = {
                "doc_id": row["doc_id"],
                "node_id": row["node_id"],
                "document_revision": row["document_revision"],
                "score": float(hit.score),
            }
            ranked_nodes.append(identity)
            if row.get("depth") == 0:
                ranked_sections.append(dict(identity))

        document_ranked_nodes = list(ranked_nodes)
        if max_per_document is not None:
            counts: dict[str, int] = {}
            quota_ranked_nodes = []
            for item in ranked_nodes:
                doc_id = item["doc_id"]
                if counts.get(doc_id, 0) >= max_per_document:
                    continue
                counts[doc_id] = counts.get(doc_id, 0) + 1
                quota_ranked_nodes.append(item)
            ranked_nodes = quota_ranked_nodes

        def stable_rank(items: list[dict]) -> list[dict]:
            items.sort(
                key=lambda item: (-item["score"], item["doc_id"], item["node_id"])
            )
            return [{**item, "rank": rank} for rank, item in enumerate(items, 1)]

        if "node" in levels:
            result["node"] = stable_rank(ranked_nodes)
        if "section" in levels:
            # Section ranking is independent of the node quota.
            result["section"] = stable_rank(ranked_sections)

        if "document" in levels:
            best: dict[str, dict] = {}
            direct_hits = self._direct_document_hits(query_tokens)
            if allowed is not None:
                direct_hits = [
                    item for item in direct_hits if item[0]["doc_id"] in allowed
                ]
            for source_rank, (row, _hit, _original_rank) in enumerate(direct_hits, 1):
                candidate = {
                    "doc_id": row["doc_id"],
                    "document_revision": row["document_revision"],
                    "source_rank": source_rank,
                }
                previous = best.get(row["doc_id"])
                if previous is None or source_rank < previous["source_rank"]:
                    best[row["doc_id"]] = candidate
            # Node evidence is also a valid document candidate.  Keep only the
            # best node per document rather than accumulating a long document's
            # many node scores.
            for source_rank, item in enumerate(stable_rank(document_ranked_nodes), 1):
                previous = best.get(item["doc_id"])
                candidate = {
                    "doc_id": item["doc_id"],
                    "document_revision": item["document_revision"],
                    "source_rank": source_rank,
                }
                if previous is None or source_rank < previous["source_rank"]:
                    best[item["doc_id"]] = candidate
            documents = list(best.values())
            documents.sort(key=lambda item: (item["source_rank"], item["doc_id"]))
            result["document"] = [
                {
                    "doc_id": item["doc_id"],
                    "document_revision": item["document_revision"],
                    "rank": rank,
                }
                for rank, item in enumerate(documents, 1)
            ]
        return result

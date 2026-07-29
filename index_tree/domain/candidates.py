"""Typed candidate search requests and results."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
from numbers import Real
from typing import Any, Literal

from ._values import freeze_json_object, thaw_json
from .errors import PageIndexError
from .refs import DocumentRef, NodeRef


SEARCH_LEVELS = ("document", "section", "node")
SEARCH_MODES = ("auto", "bm25", "semantic", "fusion")


def _clean_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _positive_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _optional_score(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{field_name} must be a real number or None")
    score = float(value)
    if not math.isfinite(score):
        raise ValueError(f"{field_name} must be finite")
    return score


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    levels: tuple[str, ...] = SEARCH_LEVELS
    doc_ids: tuple[str, ...] | None = None
    mode: Literal["auto", "bm25", "semantic", "fusion"] = "auto"
    bm25_union_top_k: int = 0
    allow_degraded: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "query", _clean_string(self.query, "query"))
        if isinstance(self.levels, (str, bytes)) or not isinstance(
            self.levels, Sequence
        ):
            raise ValueError("levels must be a sequence")
        levels = tuple(self.levels)
        if not levels or any(level not in SEARCH_LEVELS for level in levels):
            raise ValueError(f"levels must use {SEARCH_LEVELS}")
        if len(levels) != len(set(levels)):
            raise ValueError("levels must not contain duplicates")
        object.__setattr__(self, "levels", levels)

        if self.doc_ids is not None:
            if isinstance(self.doc_ids, (str, bytes)) or not isinstance(
                self.doc_ids, Sequence
            ):
                raise ValueError("doc_ids must be a sequence or None")
            doc_ids = tuple(_clean_string(value, "doc_id") for value in self.doc_ids)
            if len(doc_ids) != len(set(doc_ids)):
                raise ValueError("doc_ids must not contain duplicates")
            object.__setattr__(self, "doc_ids", doc_ids)
        if self.mode not in SEARCH_MODES:
            raise ValueError(f"mode must be one of {SEARCH_MODES}")
        if (
            isinstance(self.bm25_union_top_k, bool)
            or not isinstance(self.bm25_union_top_k, int)
            or self.bm25_union_top_k < 0
        ):
            raise ValueError("bm25_union_top_k must be a non-negative integer")
        if not isinstance(self.allow_degraded, bool):
            raise ValueError("allow_degraded must be a boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "levels": list(self.levels),
            "doc_ids": None if self.doc_ids is None else list(self.doc_ids),
            "mode": self.mode,
            "bm25_union_top_k": self.bm25_union_top_k,
            "allow_degraded": self.allow_degraded,
        }


@dataclass(frozen=True, slots=True)
class CandidateHit:
    doc_id: str
    document_revision: str
    rank: int
    node_id: str | None = None
    match_level: Literal["document", "section", "node"] = "node"
    retrieval_rank: int | None = None
    reranker_score: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        object.__setattr__(self, "rank", _positive_int(self.rank, "rank"))
        if self.node_id is not None:
            object.__setattr__(
                self, "node_id", _clean_string(self.node_id, "node_id")
            )
        if self.match_level not in SEARCH_LEVELS:
            raise ValueError(f"match_level must be one of {SEARCH_LEVELS}")
        if (self.node_id is None) != (self.match_level == "document"):
            raise ValueError(
                "document candidates must omit node_id and non-document "
                "candidates require node_id"
            )
        if self.retrieval_rank is not None:
            object.__setattr__(
                self,
                "retrieval_rank",
                _positive_int(self.retrieval_rank, "retrieval_rank"),
            )
        object.__setattr__(
            self,
            "reranker_score",
            _optional_score(self.reranker_score, "reranker_score"),
        )

    @property
    def identity(self) -> DocumentRef | NodeRef:
        if self.node_id is None:
            return DocumentRef(self.doc_id, self.document_revision)
        return NodeRef(self.doc_id, self.node_id, self.document_revision)

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "document_revision": self.document_revision,
            "node_id": self.node_id,
            "match_level": self.match_level,
            "rank": self.rank,
            "retrieval_rank": self.retrieval_rank,
            "reranker_score": self.reranker_score,
        }


@dataclass(frozen=True, slots=True)
class SearchResult:
    mode_used: str
    visible_top_k: int = 10
    document_hits: tuple[CandidateHit, ...] = ()
    node_hits: tuple[CandidateHit, ...] = ()
    warnings: tuple[PageIndexError, ...] = ()
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "mode_used", _clean_string(self.mode_used, "mode_used")
        )
        object.__setattr__(
            self,
            "visible_top_k",
            _positive_int(self.visible_top_k, "visible_top_k"),
        )
        for field_name in ("document_hits", "node_hits", "warnings"):
            value = getattr(self, field_name)
            if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
                raise ValueError(f"{field_name} must be a sequence")
            object.__setattr__(self, field_name, tuple(value))
        if any(not isinstance(hit, CandidateHit) for hit in self.document_hits):
            raise ValueError("document_hits must contain CandidateHit values")
        if any(hit.node_id is not None for hit in self.document_hits):
            raise ValueError("document_hits must contain document identities")
        if any(not isinstance(hit, CandidateHit) for hit in self.node_hits):
            raise ValueError("node_hits must contain CandidateHit values")
        if any(hit.node_id is None for hit in self.node_hits):
            raise ValueError("node_hits must contain node identities")
        if any(not isinstance(warning, PageIndexError) for warning in self.warnings):
            raise ValueError("warnings must contain PageIndexError values")
        object.__setattr__(
            self,
            "diagnostics",
            freeze_json_object(self.diagnostics, "diagnostics"),
        )

    @property
    def candidate_pool_size(self) -> int:
        return len(self.node_hits)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode_used": self.mode_used,
            "visible_top_k": self.visible_top_k,
            "candidate_pool_size": self.candidate_pool_size,
            "document_hits": [hit.to_dict() for hit in self.document_hits],
            "node_hits": [hit.to_dict() for hit in self.node_hits],
            "warnings": [warning.to_dict() for warning in self.warnings],
            "diagnostics": thaw_json(self.diagnostics, "diagnostics"),
        }


__all__ = [
    "CandidateHit",
    "SEARCH_LEVELS",
    "SEARCH_MODES",
    "SearchRequest",
    "SearchResult",
]

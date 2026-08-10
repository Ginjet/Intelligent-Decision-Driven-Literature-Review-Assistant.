from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from .dense import DenseIndexError
from .semantic import EmbeddingError
from .reranker import (
    NodePassageRegistry,
    Reranker,
    RerankerError,
    rerank_node_hits,
)
from .bm25 import SearchUnavailableError


LEVELS = ("document", "section", "node")


class CandidateSearchError(RuntimeError):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict:
        value = {"code": self.code, "message": self.message}
        if self.details:
            value["details"] = self.details
        return value


def _index_revision(lexical, dense) -> str:
    manifest = getattr(dense, "manifest", None) if dense is not None else None
    payload = {
        "bm25": getattr(lexical, "_fingerprint", None) if lexical is not None else None,
        "faiss": (manifest or {}).get("fingerprint")
        if isinstance(manifest, dict)
        else None,
    }
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    )


def _identity_key(level: str, hit: dict):
    if level == "document":
        return hit["doc_id"], hit["document_revision"]
    return hit["doc_id"], hit["document_revision"], hit["node_id"]


def _rrf_fuse(
    channel_results: dict[str, dict[str, list[dict]]], level: str, rrf_k: int
) -> list[dict]:
    contributions = {}
    for channel, result in channel_results.items():
        for item in result.get(level, []):
            key = _identity_key(level, item)
            state = contributions.setdefault(
                key,
                {
                    "doc_id": item["doc_id"],
                    "document_revision": item["document_revision"],
                    "node_id": item.get("node_id"),
                    "rrf": 0.0,
                    "levels": [],
                },
            )
            rank = int(item["rank"])
            state["rrf"] += 1.0 / (rrf_k + rank)
            state["levels"].append((rank, channel, item.get("match_level", level)))

    fused = []
    for state in contributions.values():
        levels = sorted(
            state["levels"], key=lambda value: (value[0], value[1], value[2])
        )
        match_level = levels[0][2] if levels else level
        fused.append(
            {
                "doc_id": state["doc_id"],
                "document_revision": state["document_revision"],
                "node_id": state["node_id"],
                "match_level": match_level,
                "_score": state["rrf"],
            }
        )
    fused.sort(
        key=lambda item: (
            -item["_score"],
            item["doc_id"],
            item.get("node_id") or "",
        )
    )
    return fused


def _project_node_hits(
    items: list[dict], top_k: int, max_per_document: int | None
) -> list[dict]:
    selected = []
    counts = defaultdict(int)
    for item in items:
        if max_per_document is not None and counts[item["doc_id"]] >= max_per_document:
            continue
        counts[item["doc_id"]] += 1
        selected.append(item)
        if len(selected) >= top_k:
            break
    return [
        {
            "doc_id": item["doc_id"],
            "document_revision": item["document_revision"],
            "node_id": item["node_id"],
            "match_level": item["match_level"],
            "rank": rank,
        }
        for rank, item in enumerate(selected, 1)
    ]


def _rank_channel(
    result: dict[str, list[dict]],
    levels: tuple[str, ...],
    rrf_k: int,
) -> dict[str, list[dict]]:
    return {
        level: [
            {
                **item,
                "match_level": item.get("match_level", level),
                "_score": 1.0 / (rrf_k + int(item["rank"])),
            }
            for item in result.get(level, [])
        ]
        for level in levels
    }


def _node_items_from_levels(ranked_by_level: dict[str, list[dict]]) -> list[dict]:
    node_inputs = []
    for level in ("section", "node"):
        node_inputs.extend(ranked_by_level.get(level, []))
    deduped = {}
    for item in node_inputs:
        key = (
            item["doc_id"],
            item["document_revision"],
            item["node_id"],
        )
        previous = deduped.get(key)
        if previous is None or (
            (item["_score"], item.get("match_level", ""))
            > (previous["_score"], previous.get("match_level", ""))
        ):
            deduped[key] = item
    return sorted(
        deduped.values(),
        key=lambda item: (-item["_score"], item["doc_id"], item["node_id"]),
    )


def _document_items_from_levels(
    ranked_by_level: dict[str, list[dict]],
    node_items: list[dict],
) -> list[dict]:
    best_documents = {}
    for item in ranked_by_level.get("document", []):
        key = (item["doc_id"], item["document_revision"])
        best_documents[key] = item
    for item in node_items:
        key = (item["doc_id"], item["document_revision"])
        previous = best_documents.get(key)
        if previous is None or item["_score"] > previous["_score"]:
            best_documents[key] = item
    return sorted(
        best_documents.values(),
        key=lambda item: (-item["_score"], item["doc_id"]),
    )


def _merge_document_items(
    semantic_items: list[dict],
    bm25_items: list[dict],
) -> list[dict]:
    merged = []
    seen = set()
    for item in semantic_items + bm25_items:
        key = (item["doc_id"], item["document_revision"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _merge_semantic_bm25_pool(
    semantic_hits: list[dict],
    bm25_items: list[dict],
    bm25_top_k: int,
) -> tuple[list[dict], dict]:
    prefix = bm25_items[:bm25_top_k]
    semantic_keys = {
        (item["doc_id"], item["document_revision"], item["node_id"])
        for item in semantic_hits
    }
    overlap_count = 0
    merged = [dict(item) for item in semantic_hits]
    for item in prefix:
        key = (item["doc_id"], item["document_revision"], item["node_id"])
        if key in semantic_keys:
            overlap_count += 1
            continue
        semantic_keys.add(key)
        merged.append(
            {
                "doc_id": item["doc_id"],
                "document_revision": item["document_revision"],
                "node_id": item["node_id"],
                "match_level": item["match_level"],
                "rank": len(merged) + 1,
            }
        )
    for rank, item in enumerate(merged, 1):
        item["rank"] = rank
    return merged, {
        "requested_top_k": bm25_top_k,
        "used": True,
        "semantic_pool_count": len(semantic_hits),
        "bm25_prefix_count": len(prefix),
        "overlap_count": overlap_count,
        "bm25_only_count": len(merged) - len(semantic_hits),
        "union_count": len(merged),
        "semantic_pool_preserved": all(
            (item["doc_id"], item["document_revision"], item["node_id"])
            in {
                (value["doc_id"], value["document_revision"], value["node_id"])
                for value in merged
            }
            for item in semantic_hits
        ),
    }


class CandidateSearchRuntime:
    """Fuse lexical and semantic identity ranks for the Stage 2D facade."""

    def __init__(
        self,
        lexical=None,
        dense=None,
        rrf_k: int = 60,
        *,
        reranker: Reranker | None = None,
        rerank_registry: NodePassageRegistry | None = None,
        reranker_candidates: int = 40,
        bm25_fallback_enabled: bool = True,
    ):
        if isinstance(rrf_k, bool) or not isinstance(rrf_k, int) or rrf_k <= 0:
            raise ValueError("rrf_k must be a positive integer")
        if (
            isinstance(reranker_candidates, bool)
            or not isinstance(reranker_candidates, int)
            or reranker_candidates <= 0
        ):
            raise ValueError("reranker_candidates must be a positive integer")
        if not isinstance(bm25_fallback_enabled, bool):
            raise ValueError("bm25_fallback_enabled must be a boolean")
        self.lexical = lexical
        self.dense = dense
        self.rrf_k = rrf_k
        self.reranker = reranker
        self.rerank_registry = rerank_registry
        self.reranker_candidates = reranker_candidates
        self.bm25_fallback_enabled = bm25_fallback_enabled

    def _lexical_available(self) -> bool:
        return (
            self.lexical is not None
            and getattr(self.lexical, "_fingerprint", None) is not None
        )

    def _semantic_available(self) -> bool:
        return self.dense is not None and bool(getattr(self.dense, "ready", False))

    def search(
        self,
        query: str,
        levels: list[str] | tuple[str, ...] | None = None,
        doc_ids: list[str] | None = None,
        top_k: int = 20,
        max_per_document: int | None = None,
        mode: str = "auto",
        rerank: bool = False,
        bm25_union_top_k: int = 0,
        bm25_query: str | None = None,
    ) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise CandidateSearchError(
                "invalid_query", "query must be a non-empty string."
            )
        if bm25_query is not None and (
            not isinstance(bm25_query, str) or not bm25_query.strip()
        ):
            raise CandidateSearchError(
                "invalid_bm25_query",
                "bm25_query must be a non-empty string when provided.",
            )
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0:
            raise CandidateSearchError(
                "invalid_top_k", "top_k must be a positive integer."
            )
        if max_per_document is not None and (
            isinstance(max_per_document, bool)
            or not isinstance(max_per_document, int)
            or max_per_document <= 0
        ):
            raise CandidateSearchError(
                "invalid_max_per_document",
                "max_per_document must be a positive integer or null.",
            )
        if mode not in {"auto", "bm25", "semantic", "fusion"}:
            raise CandidateSearchError(
                "invalid_mode",
                "mode must be 'auto', 'bm25', 'semantic', or 'fusion'.",
            )
        if not isinstance(rerank, bool):
            raise CandidateSearchError(
                "invalid_rerank",
                "rerank must be a boolean.",
            )
        if (
            isinstance(bm25_union_top_k, bool)
            or not isinstance(bm25_union_top_k, int)
            or bm25_union_top_k < 0
        ):
            raise CandidateSearchError(
                "invalid_bm25_union_top_k",
                "bm25_union_top_k must be a non-negative integer.",
            )
        selected_levels = tuple(LEVELS if levels is None else levels)
        if not selected_levels or any(level not in LEVELS for level in selected_levels):
            raise CandidateSearchError("invalid_levels", f"levels must use {LEVELS}.")
        if len(set(selected_levels)) != len(selected_levels):
            raise CandidateSearchError(
                "invalid_levels", "levels must not contain duplicates."
            )
        union_requested = bm25_union_top_k > 0
        if union_requested and mode not in {"auto", "semantic"}:
            raise CandidateSearchError(
                "invalid_bm25_union_mode",
                "bm25_union_top_k is supported only with auto or semantic mode.",
            )
        if union_requested and not rerank:
            raise CandidateSearchError(
                "invalid_bm25_union_rerank",
                "bm25_union_top_k requires rerank=True.",
            )
        if union_requested and max_per_document is not None:
            raise CandidateSearchError(
                "invalid_bm25_union_quota",
                "bm25_union_top_k requires max_per_document=None so the Semantic pool is preserved.",
            )
        if union_requested and not {"section", "node"}.intersection(selected_levels):
            raise CandidateSearchError(
                "invalid_bm25_union_levels",
                "bm25_union_top_k requires section or node candidates.",
            )

        lexical_available = self._lexical_available()
        semantic_available = self._semantic_available()
        semantic_query = query.strip()
        lexical_query = (
            bm25_query.strip() if bm25_query is not None else semantic_query
        )
        warnings = []
        channel_results: dict[str, dict[str, list[dict]]] = {}
        union_diagnostics = (
            {
                "requested_top_k": bm25_union_top_k,
                "used": False,
                "semantic_pool_count": 0,
                "bm25_prefix_count": 0,
                "overlap_count": 0,
                "bm25_only_count": 0,
                "union_count": 0,
                "semantic_pool_preserved": True,
            }
            if union_requested
            else None
        )

        def search_lexical() -> dict[str, list[dict]]:
            return self.lexical.search_identity_hits(
                lexical_query,
                levels=selected_levels,
                doc_ids=doc_ids,
                max_per_document=None,
            )

        def search_semantic() -> dict[str, list[dict]]:
            max_rows = max(
                [len(self.dense.rows.get(level, [])) for level in selected_levels]
                or [1]
            )
            result = self.dense.search_text(
                semantic_query,
                levels=selected_levels,
                top_k=max(1, max_rows),
                doc_ids=doc_ids,
            )
            return {
                level: [
                    {**item, "rank": rank, "match_level": level}
                    for rank, item in enumerate(result.get(level, []), 1)
                ]
                for level in selected_levels
            }

        def try_union_lexical() -> bool:
            if not lexical_available:
                union_diagnostics["fallback_reason"] = "BM25 channel is unavailable."
                warnings.append(
                    {
                        "code": "bm25_union_unavailable",
                        "message": "BM25 union was requested but the BM25 channel is unavailable; using Semantic candidates only.",
                    }
                )
                return False
            try:
                channel_results["bm25"] = search_lexical()
                return True
            except SearchUnavailableError as exc:
                union_diagnostics["fallback_reason"] = str(exc)
                warnings.append(
                    {
                        "code": "bm25_union_query_failed",
                        "message": f"BM25 union query failed; using Semantic candidates only: {exc}",
                    }
                )
                return False

        if mode == "bm25":
            if not lexical_available:
                raise CandidateSearchError(
                    "bm25_unavailable", "BM25 candidate search is unavailable."
                )
            try:
                channel_results["bm25"] = search_lexical()
            except SearchUnavailableError as exc:
                raise CandidateSearchError("bm25_unavailable", str(exc)) from exc
            mode_used = "bm25"
        elif mode == "fusion":
            if not lexical_available or not semantic_available:
                raise CandidateSearchError(
                    "fusion_unavailable",
                    "Fusion requires both BM25 and semantic channels.",
                )
            try:
                channel_results["bm25"] = search_lexical()
            except SearchUnavailableError as exc:
                raise CandidateSearchError("bm25_unavailable", str(exc)) from exc
            try:
                channel_results["semantic"] = search_semantic()
            except (DenseIndexError, EmbeddingError) as exc:
                raise CandidateSearchError("semantic_unavailable", str(exc)) from exc
            mode_used = "fusion"
        elif mode == "semantic":
            if not semantic_available:
                raise CandidateSearchError(
                    "semantic_unavailable", "Semantic candidate search is unavailable."
                )
            try:
                channel_results["semantic"] = search_semantic()
            except (DenseIndexError, EmbeddingError) as exc:
                raise CandidateSearchError("semantic_unavailable", str(exc)) from exc
            mode_used = "semantic"
            if union_requested and try_union_lexical():
                mode_used = "semantic_bm25_union"
        else:
            semantic_failure = None
            if semantic_available:
                try:
                    channel_results["semantic"] = search_semantic()
                except (DenseIndexError, EmbeddingError) as exc:
                    semantic_failure = exc
                    warnings.append(
                        {"code": "semantic_query_failed", "message": str(exc)}
                    )
            else:
                semantic_failure = SearchUnavailableError(
                    "Semantic channel is unavailable."
                )

            if "semantic" in channel_results:
                mode_used = "semantic"
                if union_requested and try_union_lexical():
                    mode_used = "semantic_bm25_union"
            else:
                if not self.bm25_fallback_enabled:
                    raise CandidateSearchError(
                        "semantic_unavailable",
                        "Semantic candidate search is unavailable and BM25 fallback is disabled.",
                    ) from semantic_failure
                if not lexical_available:
                    raise CandidateSearchError(
                        "no_search_backend",
                        "Semantic candidate search is unavailable and BM25 fallback cannot be used.",
                    ) from semantic_failure
                if not semantic_available:
                    warnings.append(
                        {
                            "code": "semantic_unavailable",
                            "message": "Semantic channel is unavailable; using BM25 fallback.",
                        }
                    )
                try:
                    channel_results["bm25"] = search_lexical()
                except SearchUnavailableError as exc:
                    raise CandidateSearchError(
                        "no_search_backend",
                        f"Semantic search and BM25 fallback both failed: {exc}",
                    ) from exc
                mode_used = "bm25"
                if union_diagnostics is not None:
                    union_diagnostics["fallback_reason"] = (
                        "Semantic channel was unavailable; using BM25 fallback."
                    )

        if mode_used == "fusion":
            ranked_by_level = {
                level: _rrf_fuse(channel_results, level, self.rrf_k)
                for level in selected_levels
            }
            node_items = _node_items_from_levels(ranked_by_level)
            node_pool_k = max(top_k, self.reranker_candidates) if rerank else top_k
            node_hits = _project_node_hits(node_items, node_pool_k, max_per_document)
            document_items = _document_items_from_levels(ranked_by_level, node_items)
        elif mode_used == "semantic_bm25_union":
            semantic_ranked = _rank_channel(
                channel_results["semantic"], selected_levels, self.rrf_k
            )
            bm25_ranked = _rank_channel(
                channel_results["bm25"], selected_levels, self.rrf_k
            )
            semantic_node_items = _node_items_from_levels(semantic_ranked)
            bm25_node_items = _node_items_from_levels(bm25_ranked)
            semantic_pool_k = max(top_k, self.reranker_candidates)
            semantic_hits = _project_node_hits(
                semantic_node_items, semantic_pool_k, None
            )
            node_hits, union_value = _merge_semantic_bm25_pool(
                semantic_hits,
                bm25_node_items,
                bm25_union_top_k,
            )
            union_diagnostics.update(union_value)
            semantic_documents = _document_items_from_levels(
                semantic_ranked, semantic_node_items
            )
            bm25_documents = _document_items_from_levels(bm25_ranked, bm25_node_items)
            document_items = _merge_document_items(semantic_documents, bm25_documents)
        else:
            primary_channel = "bm25" if mode_used == "bm25" else "semantic"
            ranked_by_level = _rank_channel(
                channel_results[primary_channel], selected_levels, self.rrf_k
            )
            node_items = _node_items_from_levels(ranked_by_level)
            node_pool_k = max(top_k, self.reranker_candidates) if rerank else top_k
            node_hits = _project_node_hits(node_items, node_pool_k, max_per_document)
            if union_diagnostics is not None and primary_channel == "semantic":
                union_diagnostics.update(
                    {
                        "semantic_pool_count": len(node_hits),
                        "union_count": len(node_hits),
                    }
                )
            document_items = _document_items_from_levels(ranked_by_level, node_items)

        reranker_diagnostics = None
        if rerank:
            reranker_diagnostics = {
                "requested": True,
                "used": False,
                "candidate_count": len(node_hits),
                "reranked_count": 0,
                "visible_top_k": min(top_k, len(node_hits)),
            }
            if node_hits and (self.reranker is None or self.rerank_registry is None):
                warnings.append(
                    {
                        "code": "reranker_unavailable",
                        "message": (
                            "Reranking was requested but no reranker runtime is "
                            "available; preserving retrieval order."
                        ),
                    }
                )
            elif node_hits:
                reranked_count = (
                    len(node_hits)
                    if mode_used == "semantic_bm25_union"
                    else min(len(node_hits), self.reranker_candidates)
                )
                original_hits = [dict(item) for item in node_hits]
                try:
                    reranked_prefix = rerank_node_hits(
                        semantic_query,
                        original_hits[:reranked_count],
                        self.rerank_registry,
                        self.reranker,
                    )
                    tail = []
                    for item in original_hits[reranked_count:]:
                        value = dict(item)
                        value["retrieval_rank"] = value["rank"]
                        tail.append(value)
                    node_hits = reranked_prefix + tail
                    for rank, item in enumerate(node_hits, 1):
                        item["rank"] = rank
                    reranker_diagnostics.update(
                        {
                            "used": True,
                            "reranked_count": reranked_count,
                            "model": self.reranker.model_fingerprint(),
                            "passages": self.rerank_registry.fingerprint(),
                        }
                    )
                except RerankerError as exc:
                    node_hits = original_hits
                    reranker_diagnostics["fallback_reason"] = str(exc)
                    warnings.append(
                        {
                            "code": "reranker_failed",
                            "message": (
                                f"Reranking failed; preserving retrieval order: {exc}"
                            ),
                        }
                    )

        document_hits = [
            {
                "doc_id": item["doc_id"],
                "document_revision": item["document_revision"],
                "rank": rank,
            }
            for rank, item in enumerate(document_items[:top_k], 1)
        ]

        diagnostics = {
            "requested_levels": list(selected_levels),
            "channels": list(channel_results),
            "runtime_device": (
                getattr(self.dense, "runtime_device", None)
                if "semantic" in channel_results
                else None
            ),
        }
        if union_diagnostics is not None:
            diagnostics["bm25_union"] = union_diagnostics
        if reranker_diagnostics is not None:
            diagnostics["reranker"] = reranker_diagnostics

        return {
            "query": semantic_query,
            "mode_used": mode_used,
            "index_revision": _index_revision(
                self.lexical if "bm25" in channel_results else None,
                self.dense if "semantic" in channel_results else None,
            ),
            "document_hits": document_hits,
            "node_hits": node_hits,
            "warnings": warnings,
            "diagnostics": diagnostics,
        }


__all__ = ["CandidateSearchError", "CandidateSearchRuntime", "LEVELS"]

"""Typed, stateless candidate retrieval for Agent-facing workflows."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any, Protocol, cast

from index_tree.domain.candidates import (
    SEARCH_LEVELS,
    CandidateHit,
    SearchRequest,
    SearchResult,
)
from index_tree.domain.errors import PageIndexError


_BASE_MODES = {"semantic", "semantic_bm25_union", "bm25", "fusion"}
_SAFE_DIAGNOSTIC_KEYS = {
    "requested_levels",
    "channels",
    "runtime_device",
    "bm25_union",
    "reranker",
}
_RERANKER_WARNING_CODES = {"reranker_unavailable", "reranker_failed"}
_UNION_WARNING_CODES = {
    "bm25_union_unavailable",
    "bm25_union_failed",
    "bm25_union_query_failed",
}
_REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SENSITIVE_KEY_RE = re.compile(
    r"(?:absolute|path|content|text|secret|credential|password|token|api[_-]?key)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|/|\\|private|content|secret|credential|password|"
    r"instruction)",
    re.IGNORECASE,
)

_UNION_DIAGNOSTIC_KEYS = {
    "requested_top_k",
    "used",
    "semantic_pool_count",
    "bm25_prefix_count",
    "overlap_count",
    "bm25_only_count",
    "union_count",
    "semantic_pool_preserved",
    "fallback_reason",
}
_RERANKER_DIAGNOSTIC_KEYS = {
    "requested",
    "used",
    "candidate_count",
    "reranked_count",
    "visible_top_k",
    "fallback_reason",
}
_RERANKER_MODEL_KEYS = {
    "schema_version",
    "provider",
    "backend",
    "model",
    "revision",
    "prompt_schema",
    "passage_schema",
    "max_length",
    "batch_size",
    "device",
    "dtype",
    "resolved_model_commit",
    "resolved_tokenizer_commit",
    "score_normalization",
    "fingerprint",
}
_RERANKER_PASSAGE_KEYS = {
    "schema",
    "schema_version",
    "row_count",
    "fingerprint",
}
_UNION_COUNT_KEYS = {
    "requested_top_k",
    "semantic_pool_count",
    "bm25_prefix_count",
    "overlap_count",
    "bm25_only_count",
    "union_count",
}
_RERANKER_COUNT_KEYS = {"candidate_count", "reranked_count", "visible_top_k"}
_SAFE_ERROR_DETAIL_KEYS = {
    "doc_id",
    "document_revision",
    "node_id",
    "mode",
    "requested_mode",
    "channel",
    "provider",
    "backend",
    "warning_code",
    "requested_top_k",
    "used",
}


class CandidateSearchBackend(Protocol):
    """The migrated and legacy CandidateSearchRuntime search contract."""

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
    ) -> Mapping[str, Any]: ...


class RevisionCatalog(Protocol):
    """Minimal workspace port used for an atomic active-revision snapshot."""

    write_lock: Any

    def list_documents(self) -> Sequence[object]: ...


def _error(code: str, message: str, **details: Any) -> PageIndexError:
    return PageIndexError(code, message, details or None)


def _contract_error(message: str, **details: Any) -> PageIndexError:
    return _error("search_contract_violation", message, **details)


def _is_json_scalar(value: object) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _is_safe_scalar(value: object) -> bool:
    """Reject scalar values that can carry an accidental local-data leak."""

    if not _is_json_scalar(value):
        return False
    return not isinstance(value, str) or not _SENSITIVE_VALUE_RE.search(value)


def _project_scalar_mapping(
    value: object,
    allowed_keys: set[str],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _contract_error("Candidate diagnostics must contain an object.")
    projected: dict[str, Any] = {}
    for key in allowed_keys:
        if key not in value or _SENSITIVE_KEY_RE.search(key):
            continue
        item = value[key]
        if _is_safe_scalar(item):
            projected[key] = item
    return projected


def _project_error_details(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    projected = _project_scalar_mapping(value, _SAFE_ERROR_DETAIL_KEYS)
    return projected or None


def _public_message(value: str, fallback: str) -> str:
    message = value.strip()
    if not message or len(message) > 500 or _SENSITIVE_VALUE_RE.search(message):
        return fallback
    return message


def _string_sequence(
    value: object,
    field_name: str,
    *,
    allowed_values: set[str] | None = None,
) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _contract_error(f"Candidate diagnostics {field_name} must be a sequence.")
    result: list[str] = []
    for index, item in enumerate(value):
        if (
            not isinstance(item, str)
            or not item.strip()
            or (allowed_values is not None and item not in allowed_values)
        ):
            raise _contract_error(
                f"Candidate diagnostics {field_name} must contain strings.",
                item_index=index,
            )
        result.append(item)
    return result


def _validate_non_negative_int(
    value: object,
    *,
    field_name: str,
    required: bool = False,
) -> int | None:
    if value is None:
        if required:
            raise _contract_error(f"Candidate diagnostics {field_name} is required.")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _contract_error(
            f"Candidate diagnostics {field_name} must be a non-negative integer."
        )
    return value


class RetrievalService:
    """Return stable candidate identities without task or answer state."""

    def __init__(
        self,
        candidates: CandidateSearchBackend,
        workspace: RevisionCatalog | None = None,
        *,
        visible_top_k: int = 10,
    ) -> None:
        if not callable(getattr(candidates, "search", None)):
            raise TypeError("candidates must provide search(...)")
        if (
            isinstance(visible_top_k, bool)
            or not isinstance(visible_top_k, int)
            or visible_top_k < 1
        ):
            raise ValueError("visible_top_k must be a positive integer")

        # CandidateRuntimeProvider exposes its store directly.  Inferring it
        # keeps legacy one-argument construction safe while new callers can
        # inject an explicit catalog/store port.
        if workspace is None:
            for attribute in ("store", "workspace_store", "workspace"):
                candidate_workspace = getattr(candidates, attribute, None)
                if callable(getattr(candidate_workspace, "list_documents", None)):
                    workspace = cast(RevisionCatalog, candidate_workspace)
                    break
        if workspace is not None:
            if not callable(getattr(workspace, "list_documents", None)):
                raise TypeError("workspace must provide list_documents(...)")
            lock = getattr(workspace, "write_lock", None)
            if not callable(getattr(lock, "__enter__", None)) or not callable(
                getattr(lock, "__exit__", None)
            ):
                raise TypeError("workspace must provide a context-manager write_lock")
            candidate_lock = getattr(candidates, "write_lock", None)
            if candidate_lock is None:
                candidate_store = getattr(candidates, "store", None)
                candidate_lock = getattr(candidate_store, "write_lock", None)
            if candidate_lock is not None and candidate_lock is not lock:
                raise TypeError(
                    "candidates and workspace must share the same write_lock"
                )
        else:
            lock = None
        self.candidates = candidates
        self.workspace = workspace
        self._write_lock = lock
        self.visible_top_k = visible_top_k

    @staticmethod
    def _request(
        request: SearchRequest | str,
        *,
        levels: Sequence[str] | None,
        doc_ids: Sequence[str] | None,
        mode: str | None,
        bm25_union_top_k: int | None,
        allow_degraded: bool | None,
    ) -> SearchRequest:
        overrides = {
            "levels": levels,
            "doc_ids": doc_ids,
            "mode": mode,
            "bm25_union_top_k": bm25_union_top_k,
            "allow_degraded": allow_degraded,
        }
        if isinstance(request, SearchRequest):
            if any(value is not None for value in overrides.values()):
                raise _error(
                    "invalid_request",
                    "SearchRequest cannot be combined with keyword overrides.",
                )
            return request
        if not isinstance(request, str):
            raise _error(
                "invalid_request", "request must be a SearchRequest or query string."
            )
        try:
            return SearchRequest(
                query=request,
                levels=tuple(SEARCH_LEVELS if levels is None else levels),
                doc_ids=None if doc_ids is None else tuple(doc_ids),
                mode=cast(Any, "auto" if mode is None else mode),
                bm25_union_top_k=(
                    0 if bm25_union_top_k is None else bm25_union_top_k
                ),
                allow_degraded=(
                    False if allow_degraded is None else allow_degraded
                ),
            )
        except (TypeError, ValueError) as exc:
            raise _error("invalid_request", str(exc)) from exc

    @staticmethod
    def _validate_union(request: SearchRequest) -> None:
        if request.bm25_union_top_k == 0:
            return
        if request.mode not in {"auto", "semantic"}:
            raise _error(
                "invalid_bm25_union_mode",
                "bm25_union_top_k is supported only with auto or semantic mode.",
            )
        if not {"section", "node"}.intersection(request.levels):
            raise _error(
                "invalid_bm25_union_levels",
                "bm25_union_top_k requires section or node candidates.",
            )

    @staticmethod
    def _backend_error(exc: Exception) -> PageIndexError:
        code = getattr(exc, "code", None)
        message = getattr(exc, "message", None)
        details = getattr(exc, "details", None)
        if (
            isinstance(code, str)
            and _ERROR_CODE_RE.fullmatch(code.strip()) is not None
            and isinstance(message, str)
        ):
            safe_details = _project_error_details(details)
            try:
                return PageIndexError(
                    code,
                    _public_message(message, "Candidate search failed."),
                    safe_details,
                )
            except (TypeError, ValueError):
                pass
        return _error(
            "search_unavailable",
            "Candidate search failed.",
        )

    @staticmethod
    def _warning(value: object, index: int) -> PageIndexError:
        if isinstance(value, PageIndexError):
            if _ERROR_CODE_RE.fullmatch(value.code) is None:
                raise _contract_error(
                    "Candidate search warning requires a public error code.",
                    warning_index=index,
                )
            try:
                return PageIndexError(
                    value.code,
                    _public_message(
                        value.message,
                        "Candidate search returned a warning.",
                    ),
                    _project_error_details(value.details),
                )
            except (TypeError, ValueError) as exc:
                raise _contract_error(
                    f"Candidate search returned an invalid warning: {exc}",
                    warning_index=index,
                ) from exc
        if not isinstance(value, Mapping):
            raise _contract_error(
                "Candidate search warnings must contain error objects.",
                warning_index=index,
            )
        code = value.get("code")
        message = value.get("message")
        details = value.get("details")
        if (
            not isinstance(code, str)
            or _ERROR_CODE_RE.fullmatch(code.strip()) is None
            or not isinstance(message, str)
        ):
            raise _contract_error(
                "Candidate search warning requires code and message strings.",
                warning_index=index,
            )
        safe_details = _project_error_details(details)
        try:
            return PageIndexError(
                code,
                _public_message(
                    message,
                    "Candidate search returned a warning.",
                ),
                safe_details,
            )
        except (TypeError, ValueError) as exc:
            raise _contract_error(
                f"Candidate search returned an invalid warning: {exc}",
                warning_index=index,
            ) from exc

    @classmethod
    def _warnings(cls, value: object) -> tuple[PageIndexError, ...]:
        if value is None:
            return ()
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise _contract_error("Candidate search warnings must be a sequence.")
        return tuple(cls._warning(item, index) for index, item in enumerate(value))

    @staticmethod
    def _hits(
        value: object,
        *,
        documents: bool,
        doc_scope: frozenset[str] | None,
    ) -> tuple[CandidateHit, ...]:
        field_name = "document_hits" if documents else "node_hits"
        if value is None:
            return ()
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise _contract_error(f"Candidate search {field_name} must be a sequence.")

        hits: list[CandidateHit] = []
        identities: set[tuple[str, ...]] = set()
        for index, raw in enumerate(value):
            if not isinstance(raw, Mapping):
                raise _contract_error(
                    f"Candidate search {field_name} must contain objects.",
                    hit_index=index,
                )
            revision = raw.get("document_revision")
            if not isinstance(revision, str) or _REVISION_RE.fullmatch(revision) is None:
                raise _contract_error(
                    f"Candidate search {field_name} returned a malformed revision.",
                    hit_index=index,
                )
            try:
                hit = CandidateHit(
                    doc_id=raw.get("doc_id"),
                    document_revision=raw.get("document_revision"),
                    node_id=None if documents else raw.get("node_id"),
                    match_level=(
                        "document" if documents else raw.get("match_level", "node")
                    ),
                    rank=raw.get("rank"),
                    retrieval_rank=(
                        None if documents else raw.get("retrieval_rank")
                    ),
                    reranker_score=(
                        None if documents else raw.get("reranker_score")
                    ),
                )
            except (TypeError, ValueError) as exc:
                raise _contract_error(
                    f"Candidate search returned an invalid {field_name} item: {exc}",
                    hit_index=index,
                ) from exc
            if hit.rank != index + 1:
                raise _contract_error(
                    f"Candidate search {field_name} ranks must match result order.",
                    hit_index=index,
                )
            if doc_scope is not None and hit.doc_id not in doc_scope:
                raise _contract_error(
                    "Candidate search returned an identity outside doc_ids scope.",
                    doc_id=hit.doc_id,
                )
            identity = (
                (hit.doc_id, hit.document_revision)
                if documents
                else (hit.doc_id, hit.document_revision, cast(str, hit.node_id))
            )
            if identity in identities:
                raise _contract_error(
                    f"Candidate search {field_name} contains a duplicate identity.",
                    hit_index=index,
                )
            identities.add(identity)
            hits.append(hit)
        return tuple(hits)

    @staticmethod
    def _diagnostics(
        raw: Mapping[str, Any],
        request: SearchRequest,
        node_hits: tuple[CandidateHit, ...],
    ) -> dict[str, Any]:
        source = raw.get("diagnostics", {})
        if not isinstance(source, Mapping):
            raise _contract_error("Candidate search diagnostics must be an object.")
        diagnostics: dict[str, Any] = {}
        if "requested_levels" in source:
            diagnostics["requested_levels"] = _string_sequence(
                source["requested_levels"],
                "requested_levels",
                allowed_values=set(SEARCH_LEVELS),
            )
        if "channels" in source:
            diagnostics["channels"] = _string_sequence(
                source["channels"],
                "channels",
                allowed_values={"semantic", "bm25"},
            )
        if "runtime_device" in source:
            runtime_device = source["runtime_device"]
            if not _is_safe_scalar(runtime_device):
                raise _contract_error(
                    "Candidate diagnostics runtime_device must be a safe scalar."
                )
            diagnostics["runtime_device"] = runtime_device

        index_revision = raw.get("index_revision")
        if index_revision is not None:
            if (
                not isinstance(index_revision, str)
                or _REVISION_RE.fullmatch(index_revision) is None
            ):
                raise _contract_error("Candidate index_revision must be a sha256 revision.")
            diagnostics["index_revision"] = index_revision

        union_source = source.get("bm25_union")
        if union_source is None:
            union = {
                "requested_top_k": request.bm25_union_top_k,
                "used": False,
                "semantic_pool_preserved": True,
            }
        else:
            if not isinstance(union_source, Mapping):
                raise _contract_error("BM25 union diagnostics must be an object.")
            if "requested_top_k" in union_source:
                _validate_non_negative_int(
                    union_source["requested_top_k"],
                    field_name="bm25_union.requested_top_k",
                    required=True,
                )
            if "used" in union_source and not isinstance(union_source["used"], bool):
                raise _contract_error(
                    "BM25 union diagnostics used must be a boolean."
                )
            if (
                "semantic_pool_preserved" in union_source
                and not isinstance(union_source["semantic_pool_preserved"], bool)
            ):
                raise _contract_error(
                    "BM25 union semantic_pool_preserved must be a boolean."
                )
            for key in _UNION_COUNT_KEYS - {"requested_top_k"}:
                if key in union_source:
                    _validate_non_negative_int(
                        union_source[key], field_name=f"bm25_union.{key}"
                    )
            union = _project_scalar_mapping(union_source, _UNION_DIAGNOSTIC_KEYS)
            _validate_non_negative_int(
                union.get("requested_top_k"),
                field_name="bm25_union.requested_top_k",
                required=True,
            )
            if union.get("used") is not True and union.get("used") is not False:
                raise _contract_error(
                    "BM25 union diagnostics used must be a boolean."
                )
            if union.get("semantic_pool_preserved") is not True:
                raise _contract_error(
                    "BM25 union did not preserve the Semantic candidate pool."
                )
            for key in _UNION_COUNT_KEYS - {"requested_top_k"}:
                if key in union:
                    _validate_non_negative_int(
                        union[key], field_name=f"bm25_union.{key}"
                    )
        if union["requested_top_k"] != request.bm25_union_top_k:
            raise _contract_error("BM25 union diagnostics do not match the request.")
        if union["used"] is True and union.get("union_count") != len(node_hits):
            raise _contract_error(
                "BM25 union diagnostics do not match the returned candidate pool."
            )
        diagnostics["bm25_union"] = union

        reranker_source = source.get("reranker")
        if reranker_source is not None:
            if not isinstance(reranker_source, Mapping):
                raise _contract_error("Reranker diagnostics must be an object.")
            if "used" in reranker_source and not isinstance(
                reranker_source["used"], bool
            ):
                raise _contract_error("Reranker diagnostics used must be a boolean.")
            for key in _RERANKER_COUNT_KEYS:
                if key in reranker_source:
                    _validate_non_negative_int(
                        reranker_source[key], field_name=f"reranker.{key}"
                    )
            reranker = _project_scalar_mapping(
                reranker_source, _RERANKER_DIAGNOSTIC_KEYS
            )
            if reranker.get("used") is not True and reranker.get("used") is not False:
                raise _contract_error("Reranker diagnostics used must be a boolean.")
            for key in _RERANKER_COUNT_KEYS:
                if key in reranker:
                    _validate_non_negative_int(
                        reranker[key], field_name=f"reranker.{key}"
                    )
            for key, allowed_keys in (
                ("model", _RERANKER_MODEL_KEYS),
                ("passages", _RERANKER_PASSAGE_KEYS),
            ):
                nested = reranker_source.get(key)
                if nested is None:
                    continue
                if _is_safe_scalar(nested):
                    reranker[key] = nested
                    continue
                if not isinstance(nested, Mapping):
                    raise _contract_error(
                        f"Reranker diagnostics {key} must be an object."
                    )
                reranker[key] = _project_scalar_mapping(nested, allowed_keys)
            diagnostics["reranker"] = reranker
        return diagnostics

    def _active_revisions(self) -> dict[str, str] | None:
        if self.workspace is None:
            return None
        try:
            records = self.workspace.list_documents()
        except PageIndexError as exc:
            raise self._backend_error(exc) from exc
        except Exception as exc:
            raise _contract_error(
                "Workspace revision catalog could not be read."
            ) from exc
        if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
            raise _contract_error("Workspace revision catalog must return a sequence.")

        active: dict[str, str] = {}
        for index, record in enumerate(records):
            if isinstance(record, Mapping):
                doc_id = record.get("doc_id")
                revision = record.get("document_revision")
            else:
                doc_id = getattr(record, "doc_id", None)
                revision = getattr(record, "document_revision", None)
            if not isinstance(doc_id, str) or not doc_id.strip():
                raise _contract_error(
                    "Workspace revision catalog returned an invalid document id.",
                    record_index=index,
                )
            doc_id = doc_id.strip()
            if not isinstance(revision, str) or _REVISION_RE.fullmatch(revision) is None:
                raise _contract_error(
                    "Workspace revision catalog returned a malformed revision.",
                    doc_id=doc_id,
                )
            if doc_id in active:
                raise _contract_error(
                    "Workspace revision catalog contains a duplicate document.",
                    doc_id=doc_id,
                )
            active[doc_id] = revision
        return active

    @staticmethod
    def _validate_active_revisions(
        document_hits: tuple[CandidateHit, ...],
        node_hits: tuple[CandidateHit, ...],
        active: Mapping[str, str] | None = None,
    ) -> None:
        revisions: dict[str, str] = {}
        for hit in (*document_hits, *node_hits):
            if _REVISION_RE.fullmatch(hit.document_revision) is None:
                raise _contract_error(
                    "Candidate search returned a malformed revision.",
                    doc_id=hit.doc_id,
                )
            if active is not None:
                expected = active.get(hit.doc_id)
                if expected is None:
                    raise _contract_error(
                        "Candidate search returned an unknown document identity.",
                        doc_id=hit.doc_id,
                    )
                if hit.document_revision != expected:
                    raise _contract_error(
                        "Candidate search returned a stale document revision.",
                        doc_id=hit.doc_id,
                    )
            previous = revisions.get(hit.doc_id)
            if previous is not None and previous != hit.document_revision:
                raise _contract_error(
                    "Candidate search returned multiple revisions for one document.",
                    doc_id=hit.doc_id,
                )
            revisions[hit.doc_id] = hit.document_revision

    @staticmethod
    def _validate_union_consistency(
        request: SearchRequest,
        raw_mode: object,
        diagnostics: Mapping[str, Any],
        warnings: tuple[PageIndexError, ...],
    ) -> None:
        union = diagnostics.get("bm25_union")
        if not isinstance(union, Mapping):
            raise _contract_error("BM25 union diagnostics must be an object.")
        used = union.get("used")
        if used is not True and used is not False:
            raise _contract_error("BM25 union diagnostics used must be a boolean.")

        if request.bm25_union_top_k == 0:
            if raw_mode == "semantic_bm25_union" or used is True:
                raise _contract_error(
                    "BM25 union cannot be used when bm25_union_top_k is zero."
                )
            return

        if raw_mode == "semantic_bm25_union":
            if used is not True:
                raise _contract_error(
                    "BM25 union mode requires used=true diagnostics."
                )
            return
        if raw_mode == "semantic":
            if used is True:
                raise _contract_error(
                    "Semantic mode cannot report a used BM25 union."
                )
            if not any(
                warning.code in _UNION_WARNING_CODES for warning in warnings
            ):
                raise _contract_error(
                    "A failed BM25 union must include a warning."
                )
            return
        if raw_mode == "bm25":
            if used is True:
                raise _contract_error(
                    "BM25 fallback cannot report a used BM25 union."
                )
            return
        raise _contract_error("Candidate search returned an unsupported union path.")

    @staticmethod
    def _base_mode(raw_mode: object, request: SearchRequest) -> str:
        if not isinstance(raw_mode, str) or raw_mode not in _BASE_MODES:
            raise _contract_error("Candidate search returned an unsupported mode_used.")
        allowed = {
            "auto": {"semantic", "semantic_bm25_union", "bm25"},
            "semantic": {"semantic", "semantic_bm25_union"},
            "bm25": {"bm25"},
            "fusion": {"fusion"},
        }[request.mode]
        if raw_mode not in allowed:
            raise _contract_error(
                "Candidate mode_used does not match the requested mode."
            )
        if raw_mode == "bm25" and request.mode == "auto":
            return "bm25_fallback"
        return raw_mode

    @staticmethod
    def _reranker_state(
        request: SearchRequest,
        node_hits: tuple[CandidateHit, ...],
        warnings: tuple[PageIndexError, ...],
        diagnostics: Mapping[str, Any],
    ) -> tuple[bool, tuple[PageIndexError, ...]]:
        reranker = diagnostics.get("reranker")
        used = isinstance(reranker, Mapping) and reranker.get("used") is True
        reranker_warnings = tuple(
            warning
            for warning in warnings
            if warning.code in _RERANKER_WARNING_CODES
        )

        if used:
            if reranker_warnings:
                raise _contract_error(
                    "Candidate search reported both reranker success and failure."
                )
            if any(
                hit.reranker_score is None or hit.retrieval_rank is None
                for hit in node_hits
            ):
                raise _contract_error(
                    "Reranked candidates must retain retrieval rank and score."
                )
            return False, warnings

        if not node_hits:
            return False, warnings

        if reranker_warnings:
            warning = reranker_warnings[0]
        else:
            warning = _error(
                "reranker_unavailable",
                "Reranking was required but the reranker was not used.",
            )
            warnings = (*warnings, warning)
        if not request.allow_degraded:
            raise _error(
                "reranker_unavailable",
                warning.message,
                requested_mode=request.mode,
                warning_code=warning.code,
            )
        return True, warnings

    def _search_unlocked(self, typed_request: SearchRequest) -> SearchResult:
        active = self._active_revisions()
        if active is not None and typed_request.doc_ids is not None:
            unknown = sorted(set(typed_request.doc_ids) - set(active))
            if unknown:
                raise _error(
                    "invalid_request",
                    "doc_ids must refer to active workspace documents.",
                    unknown_doc_ids=unknown,
                )
        try:
            raw_result = self.candidates.search(
                typed_request.query,
                levels=list(typed_request.levels),
                doc_ids=(
                    None
                    if typed_request.doc_ids is None
                    else list(typed_request.doc_ids)
                ),
                top_k=self.visible_top_k,
                max_per_document=None,
                mode=typed_request.mode,
                rerank=True,
                bm25_union_top_k=typed_request.bm25_union_top_k,
            )
        except PageIndexError as exc:
            raise self._backend_error(exc) from exc
        except Exception as exc:
            raise self._backend_error(exc) from exc
        if isinstance(raw_result, SearchResult):
            raw: Mapping[str, Any] = raw_result.to_dict()
        elif isinstance(raw_result, Mapping):
            raw = raw_result
        else:
            raise _contract_error("Candidate search must return an object.")

        doc_scope = (
            None
            if typed_request.doc_ids is None
            else frozenset(typed_request.doc_ids)
        )
        document_hits = self._hits(
            raw.get("document_hits"),
            documents=True,
            doc_scope=doc_scope,
        )
        node_hits = self._hits(
            raw.get("node_hits"),
            documents=False,
            doc_scope=doc_scope,
        )
        self._validate_active_revisions(document_hits, node_hits, active)
        warnings = self._warnings(raw.get("warnings"))
        diagnostics = self._diagnostics(raw, typed_request, node_hits)
        raw_mode = raw.get("mode_used")
        base_mode = self._base_mode(raw_mode, typed_request)
        self._validate_union_consistency(
            typed_request,
            raw_mode,
            diagnostics,
            warnings,
        )
        degraded, warnings = self._reranker_state(
            typed_request,
            node_hits,
            warnings,
            diagnostics,
        )
        mode_used = (
            f"{base_mode}_degraded"
            if degraded
            else f"{base_mode}_rerank"
        )
        try:
            return SearchResult(
                mode_used=mode_used,
                visible_top_k=self.visible_top_k,
                document_hits=document_hits,
                node_hits=node_hits,
                warnings=warnings,
                diagnostics=diagnostics,
            )
        except (TypeError, ValueError) as exc:
            raise _contract_error(
                f"Candidate search returned invalid diagnostics: {exc}"
            ) from exc

    def search(
        self,
        request: SearchRequest | str,
        *,
        levels: Sequence[str] | None = None,
        doc_ids: Sequence[str] | None = None,
        mode: str | None = None,
        bm25_union_top_k: int | None = None,
        allow_degraded: bool | None = None,
    ) -> SearchResult:
        typed_request = self._request(
            request,
            levels=levels,
            doc_ids=doc_ids,
            mode=mode,
            bm25_union_top_k=bm25_union_top_k,
            allow_degraded=allow_degraded,
        )
        self._validate_union(typed_request)
        if self._write_lock is None:
            return self._search_unlocked(typed_request)
        with self._write_lock:
            return self._search_unlocked(typed_request)

    # Keep the Stage 2D tool name available without adding a second code path.
    search_candidates = search


__all__ = ["CandidateSearchBackend", "RevisionCatalog", "RetrievalService"]

"""Typed, revision-bound catalog operations for Agent navigation.

The sidecar validator and tree projection rules live beside the migrated search
infrastructure.  This service supplies the workspace boundary: every
operation reads a single ``WorkspaceStore`` snapshot while holding the store
write lock, then returns domain values rather than JSON strings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any

from index_tree.domain.errors import PageIndexError
from index_tree.domain.models import BatchResult
from index_tree.domain.refs import DocumentRef, NodeRef
from index_tree.domain.tree import estimate_json_tokens
from index_tree.infrastructure.search.sidecar import (
    SEMANTIC_SEARCH_SCHEMA_VERSIONS,
    validate_search_sidecar,
)
from index_tree.infrastructure.workspace_store import WorkspaceSnapshot, WorkspaceStore


_SAFE_DOCUMENT_KEYS = {
    "doc_id",
    "document_revision",
    "document_type",
    "doc_name",
    "doc_description",
    "page_count",
    "line_count",
}
_SAFE_NODE_KEYS = {
    "doc_id",
    "node_id",
    "document_revision",
    "title",
    "summary",
    "visual_summary",
    "visual_items",
    "has_children",
}
_SAFE_TREE_KEYS = _SAFE_NODE_KEYS | {"nodes"}
_SAFE_ERROR_KEYS = {
    "doc_id",
    "node_id",
    "requested_revision",
    "current_revision",
    "page_count",
    "end_index",
    "line_count",
    "end_line",
}
_PATH_OR_CONTENT_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|/(?:[^/ ]+/)+|\\\\|(?:^|[ _-])(content|text|secret|credential|password)(?:$|[ _-]))",
    re.IGNORECASE,
)
_PRIVATE_SUMMARY_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|/(?:[^/ ]+/)+|\\\\|"
    r"(?:^|[ _-])(secret|credential|password)(?:$|[ _-]))",
    re.IGNORECASE,
)
_MANAGED_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_SAFE_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_PRIVATE_IDENTIFIER_RE = re.compile(
    r"(?:sk-(?:proj-)?[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]+\.)",
    re.IGNORECASE,
)
_REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


Descriptor = dict[str, Any]


@dataclass(frozen=True, slots=True)
class _CatalogNode:
    node_id: str
    parent_id: str | None
    title: str
    summary: str
    visual_summary: str
    visual_items: tuple[Descriptor, ...]
    start_index: int | None
    end_index: int | None
    line_start: int | None
    line_end: int | None
    asset_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _CatalogDocument:
    ref: DocumentRef
    descriptor: Descriptor
    nodes: dict[str, _CatalogNode]
    roots: tuple[str, ...]
    children: dict[str, tuple[str, ...]]


def _error(
    code: str, message: str, details: Mapping[str, Any] | None = None
) -> PageIndexError:
    return PageIndexError(code, message, details or None)


def _safe_message(message: object, fallback: str) -> str:
    if not isinstance(message, str):
        return fallback
    value = message.strip()
    if not value or len(value) > 500 or _PATH_OR_CONTENT_RE.search(value):
        return fallback
    return value


def _safe_text(value: object, fallback: str = "") -> str:
    if not isinstance(value, str):
        return fallback
    normalized = value.strip()
    if _PRIVATE_SUMMARY_RE.search(normalized):
        return fallback
    return normalized


def _visual_items(value: object) -> tuple[Descriptor, ...]:
    """Project direct parser visual refs into compact Agent navigation hints."""

    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    items: list[Descriptor] = []
    for raw in value:
        if not isinstance(raw, Mapping):
            continue
        visual_id = raw.get("visual_id")
        visual_type = raw.get("type")
        page = raw.get("page")
        if (
            not isinstance(visual_id, str)
            or _SAFE_NODE_ID_RE.fullmatch(visual_id.strip()) is None
            or not isinstance(visual_type, str)
            or _SAFE_NODE_ID_RE.fullmatch(visual_type.strip()) is None
            or isinstance(page, bool)
            or not isinstance(page, int)
            or page < 1
        ):
            continue
        item: Descriptor = {
            "visual_id": visual_id.strip(),
            "type": visual_type.strip(),
            "page": page,
            "caption": _safe_text(raw.get("caption")),
        }
        asset_id = raw.get("asset_id")
        if isinstance(asset_id, str) and re.fullmatch(
            r"asset-[0-9a-f]{64}", asset_id.strip()
        ):
            item["asset_id"] = asset_id.strip()
        items.append(item)
    return tuple(items)


def _safe_details(details: object) -> dict[str, Any] | None:
    if not isinstance(details, Mapping):
        return None
    result: dict[str, Any] = {}
    for key in _SAFE_ERROR_KEYS:
        value = details.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            normalized = value.strip()
            if normalized and not _PATH_OR_CONTENT_RE.search(normalized):
                result[key] = normalized
        elif isinstance(value, int) and not isinstance(value, bool):
            result[key] = value
    return result or None


def _as_page_error(
    exc: BaseException, *, fallback_code: str = "catalog_unavailable"
) -> PageIndexError:
    if isinstance(exc, PageIndexError):
        return _error(
            exc.code,
            _safe_message(exc.message, "Catalog request failed."),
            _safe_details(exc.details),
        )
    if isinstance(exc, (TypeError, ValueError)):
        return _error(
            fallback_code,
            _safe_message(str(exc), "Catalog request failed."),
        )
    return _error(fallback_code, "Catalog request failed.")


def _coerce_document_ref(value: object) -> DocumentRef:
    if not isinstance(value, DocumentRef):
        raise _error("invalid_reference", "document_ref must be a DocumentRef.")
    if (
        _MANAGED_DOC_ID_RE.fullmatch(value.doc_id) is None
        or _REVISION_RE.fullmatch(value.document_revision) is None
    ):
        raise _error("invalid_reference", "document_ref is invalid.")
    return value


def _coerce_node_ref(value: object) -> NodeRef:
    if not isinstance(value, NodeRef):
        raise _error("invalid_reference", "node_ref must be a NodeRef.")
    _coerce_document_ref(DocumentRef(value.doc_id, value.document_revision))
    if "/" in value.node_id or "\\" in value.node_id or value.node_id in {".", ".."}:
        raise _error("invalid_reference", "node_ref is invalid.")
    return value


def _validate_batch(value: object, name: str) -> Sequence[object]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("invalid_request", f"{name} must be a sequence.")
    return value


def _project_document(value: object) -> Descriptor:
    if not isinstance(value, Mapping):
        raise _error(
            "catalog_contract_violation",
            "Catalog returned an invalid document descriptor.",
        )
    return {key: deepcopy(value[key]) for key in _SAFE_DOCUMENT_KEYS if key in value}


def _project_node(value: object) -> Descriptor:
    if not isinstance(value, Mapping):
        raise _error(
            "catalog_contract_violation", "Catalog returned an invalid node descriptor."
        )
    return {key: deepcopy(value[key]) for key in _SAFE_NODE_KEYS if key in value}


def _project_tree(value: object) -> object:
    if isinstance(value, list):
        return [_project_tree(item) for item in value]
    if not isinstance(value, Mapping):
        return deepcopy(value)
    result: dict[str, Any] = {}
    for key in _SAFE_TREE_KEYS:
        if key not in value:
            continue
        if key == "nodes":
            result[key] = _project_tree(value[key])
        else:
            result[key] = deepcopy(value[key])
    return result


def _positive_extent(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _document_extent(
    metadata: Mapping[str, Any], explicit: str, collection: str | None
) -> int | None:
    value = _positive_extent(metadata.get(explicit))
    if value is not None:
        return value
    if collection is not None and isinstance(metadata.get(collection), list):
        return len(metadata[collection])
    return None


def _cursor_offset(cursor: object) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor.isascii() or not cursor.isdecimal():
        raise _error("invalid_cursor", "cursor must be a non-negative decimal offset.")
    try:
        return int(cursor)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _error(
            "invalid_cursor",
            "cursor must be a non-negative decimal offset.",
        ) from exc


def _paginate(
    values: Sequence[str], cursor: str | None, limit: int | None
) -> tuple[list[str], str | None]:
    offset = _cursor_offset(cursor)
    if limit is None:
        end = len(values)
    elif isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise _error("invalid_limit", "limit must be a positive integer or None.")
    else:
        end = min(len(values), offset + limit)
    page = list(values[offset:end]) if offset < len(values) else []
    return page, (str(end) if end < len(values) else None)


class _SnapshotCatalog:
    """Small sidecar-only catalog used after the legacy module is removed."""

    def __init__(
        self,
        *,
        documents: Mapping[str, Mapping[str, Any]],
        sidecars: Sequence[Mapping[str, Any]],
    ) -> None:
        self._documents: dict[str, _CatalogDocument] = {}
        metadata_by_id = documents
        for raw_sidecar in sidecars:
            sidecar = deepcopy(dict(raw_sidecar))
            if sidecar.get("schema_version") not in SEMANTIC_SEARCH_SCHEMA_VERSIONS:
                raise _error(
                    "unsupported_sidecar_schema",
                    "Workspace catalog requires a v2 or v3 search sidecar.",
                    {"doc_id": sidecar.get("doc_id")},
                )
            try:
                validate_search_sidecar(sidecar)
            except (TypeError, ValueError) as exc:
                raise _error(
                    "catalog_unavailable", "Current search sidecar is invalid."
                ) from exc

            doc_id = sidecar["doc_id"]
            if doc_id in self._documents:
                raise _error(
                    "duplicate_document",
                    "Duplicate search sidecar for a document.",
                    {"doc_id": doc_id},
                )
            metadata = metadata_by_id.get(doc_id, {})
            if not isinstance(metadata, Mapping):
                raise _error("catalog_unavailable", "Document metadata is invalid.")
            revision = sidecar["document_revision"]
            metadata_revision = metadata.get("document_revision")
            if metadata_revision is not None and metadata_revision != revision:
                raise _error(
                    "catalog_revision_mismatch",
                    "Document metadata and search sidecar disagree.",
                    {"doc_id": doc_id},
                )

            document = sidecar["document"]
            doc_type = document["doc_type"]
            descriptor: Descriptor = {
                "doc_id": doc_id,
                "document_revision": revision,
                "document_type": doc_type,
                "doc_name": _safe_text(document.get("doc_name")),
                "doc_description": _safe_text(document.get("doc_description")),
            }
            if doc_type == "pdf":
                descriptor["page_count"] = _document_extent(
                    metadata, "page_count", "pages"
                )
            else:
                descriptor["line_count"] = _document_extent(
                    metadata, "line_count", None
                )

            raw_nodes = sidecar["nodes"]
            roots: list[str] = []
            children: dict[str, list[str]] = {node["node_id"]: [] for node in raw_nodes}
            for node in raw_nodes:
                parent_id = node.get("parent_id")
                if parent_id is None:
                    roots.append(node["node_id"])
                elif parent_id in children:
                    children[parent_id].append(node["node_id"])
                else:
                    raise _error(
                        "catalog_unavailable",
                        "Search sidecar contains an invalid parent.",
                    )

            subtree_line_ends: dict[str, int | None] = {}
            if doc_type == "md":
                for node in reversed(raw_nodes):
                    candidates = [node.get("line_end")]
                    candidates.extend(
                        subtree_line_ends[child] for child in children[node["node_id"]]
                    )
                    values = [value for value in candidates if isinstance(value, int)]
                    subtree_line_ends[node["node_id"]] = max(values, default=None)

            node_by_id: dict[str, _CatalogNode] = {}
            for node in raw_nodes:
                node_id = node["node_id"]
                line_end = (
                    subtree_line_ends.get(node_id)
                    if doc_type == "md"
                    else node.get("line_end")
                )
                asset_ids: list[str] = []
                for visual_ref in node.get("visual_refs", []):
                    if not isinstance(visual_ref, Mapping):
                        continue
                    asset_id = visual_ref.get("asset_id")
                    if isinstance(asset_id, str) and asset_id not in asset_ids:
                        # The persisted visual index uses asset-<sha256>; only
                        # expose identifiers that satisfy that stable shape.
                        if re.fullmatch(r"asset-[0-9a-f]{64}", asset_id.strip()):
                            asset_ids.append(asset_id.strip())
                catalog_node = _CatalogNode(
                    node_id=node_id,
                    parent_id=node.get("parent_id"),
                    title=_safe_text(node.get("title")),
                    summary=_safe_text(node.get("summary")),
                    visual_summary=_safe_text(node.get("visual_summary")),
                    visual_items=_visual_items(node.get("visual_refs")),
                    start_index=node.get("start_index"),
                    end_index=node.get("end_index"),
                    line_start=node.get("line_start"),
                    line_end=line_end,
                    asset_ids=tuple(asset_ids),
                )
                extent_key = "page_count" if doc_type == "pdf" else "line_count"
                extent = descriptor.get(extent_key)
                end_value = (
                    catalog_node.end_index
                    if doc_type == "pdf"
                    else catalog_node.line_end
                )
                if (
                    isinstance(extent, int)
                    and isinstance(end_value, int)
                    and end_value > extent
                ):
                    raise _error(
                        "catalog_evidence_mismatch",
                        "A catalog node exceeds the document extent.",
                        {"doc_id": doc_id, "node_id": node_id},
                    )
                node_by_id[node_id] = catalog_node

            self._documents[doc_id] = _CatalogDocument(
                ref=DocumentRef(doc_id, revision),
                descriptor=descriptor,
                nodes=node_by_id,
                roots=tuple(roots),
                children={node_id: tuple(ids) for node_id, ids in children.items()},
            )
        self._ordered_doc_ids = tuple(sorted(self._documents))

    def current_document_ref(self, doc_id: str) -> DocumentRef:
        if (
            not isinstance(doc_id, str)
            or _MANAGED_DOC_ID_RE.fullmatch(doc_id.strip()) is None
        ):
            raise _error("invalid_reference", "doc_id is invalid.")
        normalized = doc_id.strip()
        document = self._documents.get(normalized)
        if document is None:
            raise _error(
                "unknown_document",
                "Document is not present in the workspace catalog.",
                {"doc_id": normalized},
            )
        return document.ref

    def current_node_ref(self, doc_id: str, node_id: str) -> NodeRef:
        document_ref = self.current_document_ref(doc_id)
        if (
            not isinstance(node_id, str)
            or not node_id.strip()
            or "/" in node_id
            or "\\" in node_id
            or node_id.strip() in {".", ".."}
        ):
            raise _error("invalid_reference", "node_id is invalid.")
        normalized = node_id.strip()
        document = self._documents[document_ref.doc_id]
        if normalized not in document.nodes:
            raise _error(
                "unknown_node",
                "Node is not present in the document.",
                {"doc_id": doc_id, "node_id": normalized},
            )
        return NodeRef(document_ref.doc_id, normalized, document_ref.document_revision)

    def _resolve_document(self, ref: DocumentRef) -> _CatalogDocument:
        document = self._documents.get(ref.doc_id)
        if document is None:
            raise _error(
                "unknown_document",
                "Document is not present in the workspace catalog.",
                {"doc_id": ref.doc_id},
            )
        if ref.document_revision != document.ref.document_revision:
            raise _error(
                "stale_revision",
                "Document reference does not match the active revision.",
                {
                    "doc_id": ref.doc_id,
                    "requested_revision": ref.document_revision,
                    "current_revision": document.ref.document_revision,
                },
            )
        return document

    def _resolve_node(self, ref: NodeRef) -> tuple[_CatalogDocument, _CatalogNode]:
        document = self._resolve_document(
            DocumentRef(ref.doc_id, ref.document_revision)
        )
        node = document.nodes.get(ref.node_id)
        if node is None:
            raise _error(
                "unknown_node",
                "Node is not present in the document.",
                {"doc_id": ref.doc_id, "node_id": ref.node_id},
            )
        return document, node

    @staticmethod
    def _node_projection(
        ref: NodeRef, document: _CatalogDocument, node: _CatalogNode
    ) -> Descriptor:
        result: Descriptor = {
            **ref.to_dict(),
            "title": node.title,
            "summary": node.summary,
            "has_children": bool(document.children[ref.node_id]),
        }
        if node.visual_summary:
            result["visual_summary"] = node.visual_summary
        if node.visual_items:
            result["visual_items"] = [dict(item) for item in node.visual_items]
        return result

    def list_document_refs(
        self, cursor: str | None, limit: int | None
    ) -> dict[str, Any]:
        ids, next_cursor = _paginate(self._ordered_doc_ids, cursor, limit)
        return {
            "documents": [self._documents[doc_id].ref.to_dict() for doc_id in ids],
            "next_cursor": next_cursor,
        }

    def document_descriptor(self, ref: DocumentRef) -> Descriptor:
        return deepcopy(self._resolve_document(ref).descriptor)

    def node_descriptor(self, ref: NodeRef) -> Descriptor:
        document, node = self._resolve_node(ref)
        return self._node_projection(ref, document, node)

    def list_root_nodes(
        self, ref: DocumentRef, cursor: str | None, limit: int | None
    ) -> dict[str, Any]:
        document = self._resolve_document(ref)
        ids, next_cursor = _paginate(document.roots, cursor, limit)
        return {**ref.to_dict(), "root_node_ids": ids, "next_cursor": next_cursor}

    @staticmethod
    def _guide_item(node: _CatalogNode) -> Descriptor:
        if _SAFE_NODE_ID_RE.fullmatch(
            node.node_id
        ) is None or _PRIVATE_IDENTIFIER_RE.search(node.node_id):
            raise _error(
                "catalog_unavailable",
                "Catalog node identity is invalid.",
            )
        result: Descriptor = {
            "node_id": node.node_id,
            "summary": node.summary,
        }
        if node.visual_summary:
            result["visual_summary"] = node.visual_summary
        return result

    def get_node_guide(
        self,
        ref: NodeRef,
        cursor: str | None,
        limit: int | None,
    ) -> dict[str, Any]:
        document, node = self._resolve_node(ref)
        child_ids, next_cursor = _paginate(
            document.children[ref.node_id],
            cursor,
            limit,
        )
        parent = None
        if node.parent_id is not None:
            parent_node = document.nodes.get(node.parent_id)
            if parent_node is None:
                raise _error(
                    "catalog_unavailable",
                    "Search sidecar contains an invalid parent.",
                )
            parent = self._guide_item(parent_node)
        return {
            "doc_id": document.ref.doc_id,
            "document_revision": document.ref.document_revision,
            "parent": parent,
            "node": self._guide_item(node),
            "children": [
                self._guide_item(document.nodes[node_id]) for node_id in child_ids
            ],
            "next_cursor": next_cursor,
        }

    def _tree_node(self, document: _CatalogDocument, node_id: str) -> Descriptor:
        node = document.nodes[node_id]
        ref = NodeRef(document.ref.doc_id, node_id, document.ref.document_revision)
        result = self._node_projection(ref, document, node)
        child_ids = document.children[node_id]
        if child_ids:
            result["nodes"] = [
                self._tree_node(document, child_id) for child_id in child_ids
            ]
        return result

    def get_document_tree(self, ref: DocumentRef, token_budget: int) -> dict[str, Any]:
        if (
            isinstance(token_budget, bool)
            or not isinstance(token_budget, int)
            or token_budget < 1
        ):
            raise _error(
                "invalid_token_budget", "token_budget must be a positive integer."
            )
        document = self._resolve_document(ref)
        tree = [self._tree_node(document, node_id) for node_id in document.roots]
        result: dict[str, Any] = {
            **ref.to_dict(),
            "requires_navigation": False,
            "tree": tree,
            "estimated_tokens": 0,
        }
        estimate = 0
        for _ in range(8):
            result["estimated_tokens"] = estimate
            updated = estimate_json_tokens(result)
            if updated == estimate:
                break
            estimate = updated
        result["estimated_tokens"] = estimate
        if estimate > token_budget:
            result.pop("tree", None)
            result["requires_navigation"] = True
            result["root_nodes"] = [
                {
                    key: value
                    for key, value in node.items()
                    if key in {"node_id", "title", "summary", "visual_summary", "has_children"}
                }
                for node in tree
            ]
        return result


class CatalogService:
    """Expose immutable identity/navigation operations for one workspace."""

    def __init__(self, workspace: WorkspaceStore) -> None:
        if not isinstance(workspace, WorkspaceStore):
            raise TypeError("workspace must be a WorkspaceStore")
        lock = getattr(workspace, "write_lock", None)
        if not callable(getattr(lock, "__enter__", None)) or not callable(
            getattr(lock, "__exit__", None)
        ):
            raise TypeError("workspace must provide a context-manager write_lock")
        self.workspace = workspace
        self.store = workspace
        self._write_lock = lock
        self._cached_token: str | None = None
        self._cached_catalog: _SnapshotCatalog | None = None

    def _catalog_unlocked(self) -> tuple[WorkspaceSnapshot, _SnapshotCatalog]:
        """Build or fetch a sidecar-only catalog while ``_write_lock`` is held."""

        try:
            snapshot = self.workspace.snapshot()
        except Exception as exc:
            raise _as_page_error(exc) from exc
        if (
            self._cached_token == snapshot.corpus_token
            and self._cached_catalog is not None
        ):
            return snapshot, self._cached_catalog

        documents: dict[str, dict[str, Any]] = {}
        sidecars: list[dict[str, Any]] = []
        try:
            for record in snapshot.records:
                document = snapshot.load_document(record.doc_id)
                raw_sidecar = document.get("search_sidecar")
                if not isinstance(raw_sidecar, Mapping):
                    raise _error(
                        "catalog_unavailable",
                        "Current document search sidecar is unavailable.",
                        {"doc_id": record.doc_id},
                    )
                sidecar = deepcopy(dict(raw_sidecar))
                sidecar_document = sidecar.get("document")
                if sidecar.get("doc_id") != record.doc_id:
                    raise _error(
                        "catalog_identity_mismatch",
                        "Document metadata and search sidecar disagree.",
                        {"doc_id": record.doc_id},
                    )
                if sidecar.get("document_revision") != record.document_revision:
                    raise _error(
                        "catalog_revision_mismatch",
                        "Document metadata and search sidecar disagree.",
                        {"doc_id": record.doc_id},
                    )
                if (
                    not isinstance(sidecar_document, Mapping)
                    or sidecar_document.get("doc_type") != record.document_type
                ):
                    raise _error(
                        "catalog_type_mismatch",
                        "Document metadata and search sidecar disagree.",
                        {"doc_id": record.doc_id},
                    )
                sidecars.append(sidecar)
                metadata: dict[str, Any] = {
                    "type": record.document_type,
                    "document_type": record.document_type,
                    "doc_name": record.doc_name,
                    "document_revision": record.document_revision,
                }
                for key in ("page_count", "line_count", "pages"):
                    candidate = document.get(key)
                    if candidate is not None:
                        metadata[key] = deepcopy(candidate)
                documents[record.doc_id] = metadata
            catalog = _SnapshotCatalog(documents=documents, sidecars=sidecars)
        except Exception as exc:
            raise _as_page_error(exc) from exc

        self._cached_token = snapshot.corpus_token
        self._cached_catalog = catalog
        return snapshot, catalog

    def _run(self, operation):
        """Run one read under the workspace lock and raise errors after unlock.

        ``PageIndexError`` is a frozen dataclass that also subclasses
        ``Exception``.  Raising it from a context manager can make Python
        attempt to assign a traceback onto the frozen instance, so conversion
        is deliberately completed before leaving the lock context.
        """

        result = None
        error: PageIndexError | None = None
        with self._write_lock:
            try:
                _, catalog = self._catalog_unlocked()
                result = operation(catalog)
            except Exception as exc:
                error = _as_page_error(exc)
        if error is not None:
            raise error
        return result

    @staticmethod
    def _require_cursor_limit(cursor: str | None, limit: int | None) -> None:
        # Keep the established cursor/limit error codes at this boundary.
        _cursor_offset(cursor)
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise _error("invalid_limit", "limit must be a positive integer or None.")

    def current_document_ref(self, doc_id: str) -> DocumentRef:
        return self._run(lambda catalog: catalog.current_document_ref(doc_id))

    def current_node_ref(self, doc_id: str, node_id: str) -> NodeRef:
        return self._run(lambda catalog: catalog.current_node_ref(doc_id, node_id))

    def list_document_refs(
        self,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        self._require_cursor_limit(cursor, limit)
        return self._run(lambda catalog: catalog.list_document_refs(cursor, limit))

    def list_document_descriptors(
        self,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return one management page of descriptors from one snapshot."""

        self._require_cursor_limit(cursor, limit)

        def operation(catalog: _SnapshotCatalog) -> dict[str, Any]:
            listing = catalog.list_document_refs(cursor, limit)
            descriptors = [
                _project_document(
                    catalog.document_descriptor(
                        _coerce_document_ref(DocumentRef.from_dict(value))
                    )
                )
                for value in listing["documents"]
            ]
            return {
                "documents": descriptors,
                "next_cursor": listing["next_cursor"],
            }

        return self._run(operation)

    def get_document_descriptors(
        self,
        document_refs: Sequence[DocumentRef],
    ) -> list[BatchResult[Descriptor]]:
        values = _validate_batch(document_refs, "document_refs")

        def operation(catalog: _SnapshotCatalog) -> list[BatchResult[Descriptor]]:
            results: list[BatchResult[Descriptor]] = []
            for index, value in enumerate(values):
                try:
                    ref = _coerce_document_ref(value)
                    results.append(
                        BatchResult.success(
                            index, _project_document(catalog.document_descriptor(ref))
                        )
                    )
                except Exception as exc:
                    results.append(
                        BatchResult.failure(
                            index,
                            _as_page_error(exc, fallback_code="invalid_reference"),
                        )
                    )
            return results

        return self._run(operation)

    def get_node_descriptors(
        self,
        node_refs: Sequence[NodeRef],
    ) -> list[BatchResult[Descriptor]]:
        values = _validate_batch(node_refs, "node_refs")

        def operation(catalog: _SnapshotCatalog) -> list[BatchResult[Descriptor]]:
            results: list[BatchResult[Descriptor]] = []
            for index, value in enumerate(values):
                try:
                    ref = _coerce_node_ref(value)
                    results.append(
                        BatchResult.success(
                            index, _project_node(catalog.node_descriptor(ref))
                        )
                    )
                except Exception as exc:
                    results.append(
                        BatchResult.failure(
                            index,
                            _as_page_error(exc, fallback_code="invalid_reference"),
                        )
                    )
            return results

        return self._run(operation)

    def list_root_nodes(
        self,
        document_ref: DocumentRef,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        self._require_cursor_limit(cursor, limit)
        ref = _coerce_document_ref(document_ref)
        result = self._run(lambda catalog: catalog.list_root_nodes(ref, cursor, limit))
        return {
            "doc_id": ref.doc_id,
            "document_revision": ref.document_revision,
            "root_node_ids": [str(node_id) for node_id in result["root_node_ids"]],
            "next_cursor": result.get("next_cursor"),
        }

    def get_node_guide(
        self,
        node_ref: NodeRef,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        self._require_cursor_limit(cursor, limit)
        ref = _coerce_node_ref(node_ref)
        return self._run(lambda catalog: catalog.get_node_guide(ref, cursor, limit))

    def get_document_tree(
        self, document_ref: DocumentRef, token_budget: int
    ) -> dict[str, Any]:
        ref = _coerce_document_ref(document_ref)
        result = self._run(lambda catalog: catalog.get_document_tree(ref, token_budget))
        projected: dict[str, Any] = {
            "doc_id": ref.doc_id,
            "document_revision": ref.document_revision,
            "requires_navigation": bool(result.get("requires_navigation")),
            "estimated_tokens": int(result.get("estimated_tokens", 0)),
        }
        if "tree" in result:
            projected["tree"] = _project_tree(result["tree"])
        if "root_nodes" in result:
            projected["root_nodes"] = [dict(node) for node in result["root_nodes"]]
        return projected


__all__ = ["CatalogService"]

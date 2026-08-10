"""Typed, revision-safe access to document evidence.

The service exposes deterministic material reads to an Agent without leaking
workspace paths.  Each batch is evaluated against one WorkspaceStore snapshot
while holding the store write lock, so an update cannot mix old references with
new document bytes.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from copy import deepcopy
import hashlib
import math
import ntpath
from pathlib import Path, PurePosixPath
import re
from typing import Any, TypeVar

from index_tree.domain.errors import PageIndexError
from index_tree.domain.models import BatchResult, DocumentRecord
from index_tree.domain.refs import (
    DocumentRef,
    ExtractedAssetRef,
    LineRangeRef,
    NodeRef,
    PageRef,
    RenderedPageRef,
)
from index_tree.infrastructure.assets import read_asset
from index_tree.infrastructure.pages import (
    IMAGE_DPI,
    IMAGE_FORMAT,
    RENDER_PROFILE,
    PageRenderError,
    render_pdf_page_bytes,
)
from index_tree.infrastructure.search.sidecar import (
    build_search_sidecar,
    validate_search_sidecar,
)
from index_tree.infrastructure.workspace_store import WorkspaceSnapshot, WorkspaceStore


RefT = TypeVar("RefT", DocumentRef, NodeRef, PageRef, LineRangeRef, ExtractedAssetRef)
_MANAGED_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_ASSET_ID_RE = re.compile(r"^asset-[0-9a-f]{64}$")
_UNSAFE_PUBLIC_KEY_RE = re.compile(
    r"(?:^|_)(?:absolute_?)?(?:path|source|output|uri|url)(?:$|_)",
    re.IGNORECASE,
)
_SECRET_KEY_RE = re.compile(
    r"(?:secret|credential|password|token|api[_-]?key)", re.IGNORECASE
)
_ABSOLUTE_PATH_VALUE_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|(?:^|\s)/[^\s]*|\\\\|file://)", re.IGNORECASE
)
_REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SAFE_ERROR_DETAIL_KEYS = {
    "asset_id",
    "current_revision",
    "doc_id",
    "node_id",
    "physical_page",
    "requested_revision",
}


def _error(code: str, message: str, **details: Any) -> PageIndexError:
    return PageIndexError(code, message, details or None)


def _invalid_reference(message: str) -> PageIndexError:
    return _error("invalid_reference", message)


def _coerce_ref(value: object, ref_type: type[RefT]) -> RefT:
    if isinstance(value, ref_type):
        ref = value
    else:
        if not isinstance(value, Mapping):
            raise ValueError(f"{ref_type.__name__} must be an object")
        ref = ref_type.from_dict(value)
    if _MANAGED_DOC_ID_RE.fullmatch(ref.doc_id) is None:
        raise ValueError("doc_id is invalid")
    if (
        _REVISION_RE.fullmatch(ref.document_revision) is None
        or _ABSOLUTE_PATH_VALUE_RE.search(ref.document_revision)
        or "/" in ref.document_revision
        or "\\" in ref.document_revision
        or ref.document_revision in {".", ".."}
    ):
        raise ValueError("document_revision is invalid")
    if isinstance(ref, NodeRef) and (
        "/" in ref.node_id or "\\" in ref.node_id or ref.node_id in {".", ".."}
    ):
        raise ValueError("node_id is invalid")
    return ref


def _validate_batch(values: object, name: str) -> list[object]:
    if (
        isinstance(values, (str, bytes, bytearray, Mapping))
        or not isinstance(values, Sequence)
    ):
        raise _error("invalid_request", f"{name} must be a list.")
    return list(values)


def _is_link_like(path: Path) -> bool:
    try:
        return path.is_symlink() or (
            hasattr(path, "is_junction") and path.is_junction()
        )
    except OSError:
        return True


def _is_json_scalar(value: object) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int, bool))


def _safe_public_value(value: object, *, strip_path_values: bool = False) -> Any:
    if _is_json_scalar(value):
        if (
            strip_path_values
            and isinstance(value, str)
            and _ABSOLUTE_PATH_VALUE_RE.search(value.strip())
        ):
            return _UNSAFE
        return value
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if _UNSAFE_PUBLIC_KEY_RE.search(key) or _SECRET_KEY_RE.search(key):
                continue
            projected = _safe_public_value(
                item, strip_path_values=strip_path_values
            )
            if projected is not _UNSAFE:
                result[key] = projected
        return result
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return [
            projected
            for item in value
            if (
                projected := _safe_public_value(
                    item, strip_path_values=strip_path_values
                )
            )
            is not _UNSAFE
        ]
    return _UNSAFE


_UNSAFE = object()


def _safe_parsed_block(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project only the canonical parser block fields."""

    result: dict[str, Any] = {}
    for key in ("page", "block_id", "content_type", "text", "asset_id", "bbox"):
        if key not in value:
            continue
        if key == "text" and not isinstance(value[key], str):
            continue
        projected = _safe_public_value(
            value[key], strip_path_values=key != "text"
        )
        if projected is not _UNSAFE:
            result[key] = projected
    return result


class EvidenceService:
    """Resolve node identities and read current Markdown/PDF evidence."""

    def __init__(self, workspace: WorkspaceStore) -> None:
        if not isinstance(workspace, WorkspaceStore):
            raise TypeError("workspace must be a WorkspaceStore")
        self.workspace = workspace
        self.store = workspace
        self._write_lock = workspace.write_lock

    @staticmethod
    def _record_map(snapshot: WorkspaceSnapshot) -> dict[str, DocumentRecord]:
        return {record.doc_id: record for record in snapshot.records}

    def _snapshot(self) -> WorkspaceSnapshot:
        try:
            snapshot = self.workspace.snapshot()
        except PageIndexError:
            raise
        except Exception as exc:
            raise _error(
                "evidence_unavailable",
                "The active workspace evidence snapshot is unavailable.",
            ) from exc
        if not isinstance(snapshot, WorkspaceSnapshot):
            raise _error(
                "evidence_unavailable",
                "The active workspace evidence snapshot is unavailable.",
            )
        return snapshot

    @staticmethod
    def _active_document(
        snapshot: WorkspaceSnapshot,
        records: Mapping[str, DocumentRecord],
        *,
        doc_id: str,
        revision: str,
    ) -> tuple[DocumentRecord, dict[str, Any]]:
        record = records.get(doc_id)
        if record is None:
            raise _error(
                "unknown_document",
                "The document is not present in the active workspace.",
                doc_id=doc_id,
            )
        if revision != record.document_revision:
            raise _error(
                "stale_revision",
                "The evidence reference does not match the active document revision.",
                doc_id=doc_id,
                requested_revision=revision,
                current_revision=record.document_revision,
            )
        try:
            document = snapshot.load_document(doc_id)
        except (KeyError, TypeError, ValueError) as exc:
            raise _error(
                "evidence_unavailable",
                "The active document material is unavailable.",
                doc_id=doc_id,
            ) from exc
        document_revision = document.get("document_revision")
        if document_revision is not None and document_revision != revision:
            raise _error(
                "stale_revision",
                "The stored document does not match the active document revision.",
                doc_id=doc_id,
                requested_revision=revision,
                current_revision=str(document_revision),
            )
        document_doc_id = document.get("doc_id")
        if document_doc_id is not None and document_doc_id != doc_id:
            raise _error(
                "evidence_unavailable",
                "The active document identity is inconsistent.",
                doc_id=doc_id,
            )
        return record, document

    @staticmethod
    def _sidecar(
        record: DocumentRecord,
        document: Mapping[str, Any],
    ) -> dict[str, Any]:
        candidate = document.get("search_sidecar")
        if isinstance(candidate, Mapping):
            sidecar = deepcopy(dict(candidate))
            try:
                validate_search_sidecar(sidecar)
            except (TypeError, ValueError) as exc:
                raise _error(
                    "evidence_unavailable",
                    "The active document search sidecar is invalid.",
                    doc_id=record.doc_id,
                ) from exc
        else:
            canonical = deepcopy(dict(document))
            canonical.pop("search_sidecar", None)
            canonical.pop("document_revision", None)
            try:
                sidecar = build_search_sidecar(
                    record.doc_id,
                    canonical,
                    source_hash=canonical.get("source_content_hash"),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise _error(
                    "evidence_unavailable",
                    "The active document search sidecar is unavailable.",
                    doc_id=record.doc_id,
                ) from exc
        if (
            sidecar.get("doc_id") != record.doc_id
            or sidecar.get("document_revision") != record.document_revision
        ):
            raise _error(
                "evidence_unavailable",
                "The active document search sidecar is inconsistent.",
                doc_id=record.doc_id,
            )
        document_source_hash = document.get("source_content_hash")
        sidecar_source_hash = sidecar.get("source_content_hash")
        if (
            document_source_hash is not None
            and sidecar_source_hash is not None
            and document_source_hash != sidecar_source_hash
        ):
            raise _error(
                "evidence_unavailable",
                "The active document source identity is inconsistent.",
                doc_id=record.doc_id,
            )
        sidecar_document = sidecar.get("document")
        if (
            not isinstance(sidecar_document, Mapping)
            or sidecar_document.get("doc_type") != record.document_type
        ):
            raise _error(
                "evidence_unavailable",
                "The active document search sidecar type is inconsistent.",
                doc_id=record.doc_id,
            )
        return sidecar

    def _managed_path(self, relative_value: str) -> Path:
        if not isinstance(relative_value, str) or not relative_value.strip():
            raise _error(
                "evidence_unavailable", "The managed document material is unavailable."
            )
        raw = relative_value.strip().replace("\\", "/")
        drive, _tail = ntpath.splitdrive(raw)
        relative = PurePosixPath(raw)
        if (
            drive
            or relative.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise _error(
                "evidence_unavailable", "The managed document material is unavailable."
            )
        root = self.workspace.workspace.resolve(strict=False)
        candidate = root.joinpath(*relative.parts)
        current = root
        if _is_link_like(root):
            raise _error(
                "evidence_unavailable", "The managed document material is unavailable."
            )
        for part in relative.parts:
            current = current / part
            if _is_link_like(current):
                raise _error(
                    "evidence_unavailable",
                    "The managed document material is unavailable.",
                )
        try:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise _error(
                "evidence_unavailable", "The managed document material is unavailable."
            ) from exc
        return resolved

    def _source_bytes(
        self,
        record: DocumentRecord,
        document: Mapping[str, Any],
    ) -> bytes:
        source = self._managed_path(record.source_relative_path)
        if not source.is_file() or _is_link_like(source):
            raise _error(
                "evidence_unavailable",
                "The managed source material is unavailable.",
                doc_id=record.doc_id,
            )
        try:
            payload = source.read_bytes()
        except OSError as exc:
            raise _error(
                "evidence_unavailable",
                "The managed source material is unavailable.",
                doc_id=record.doc_id,
            ) from exc
        sidecar = self._sidecar(record, document)
        expected_hash = sidecar.get("source_content_hash")
        if expected_hash is None:
            expected_hash = document.get("source_content_hash")
        if expected_hash is not None:
            if not isinstance(expected_hash, str) or _REVISION_RE.fullmatch(
                expected_hash
            ) is None:
                raise _error(
                    "evidence_unavailable",
                    "The managed source identity is unavailable.",
                    doc_id=record.doc_id,
                )
            actual_hash = "sha256:" + hashlib.sha256(payload).hexdigest()
            if actual_hash != expected_hash:
                raise _error(
                    "evidence_unavailable",
                    "The managed source does not match the active revision.",
                    doc_id=record.doc_id,
                )
        return payload

    def get_document_source(
        self,
        document_ref: DocumentRef | Mapping[str, object],
    ) -> bytes:
        """Read the active PDF source for one revision-bound document ref."""

        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            try:
                ref = _coerce_ref(document_ref, DocumentRef)
            except (TypeError, ValueError) as exc:
                raise _invalid_reference("The document reference is invalid.") from exc
            record, document = self._active_document(
                snapshot,
                records,
                doc_id=ref.doc_id,
                revision=ref.document_revision,
            )
            if record.document_type != "pdf":
                raise _error(
                    "source_unavailable",
                    "Original source material is only available for PDF documents.",
                    doc_id=ref.doc_id,
                )
            return self._source_bytes(record, document)

    def _asset_root(self, record: DocumentRecord) -> Path:
        root = self._managed_path(f"documents/{record.doc_id}/assets")
        if _is_link_like(root):
            raise _error(
                "asset_unavailable",
                "The parser-extracted asset is unavailable.",
                doc_id=record.doc_id,
            )
        return root

    @staticmethod
    def _failure(index: int, exc: BaseException) -> BatchResult[dict[str, Any]]:
        if isinstance(exc, PageIndexError):
            safe_details: dict[str, Any] = {}
            for key, value in dict(exc.details or {}).items():
                if key not in _SAFE_ERROR_DETAIL_KEYS:
                    continue
                projected = _safe_public_value(value, strip_path_values=True)
                if projected is not _UNSAFE and _is_json_scalar(projected):
                    safe_details[key] = projected
            message = exc.message.strip()
            if (
                not message
                or len(message) > 500
                or _ABSOLUTE_PATH_VALUE_RE.search(message)
                or _SECRET_KEY_RE.search(message)
            ):
                message = "The requested evidence is unavailable."
            error = _error(exc.code, message, **safe_details)
        elif isinstance(exc, (TypeError, ValueError)):
            error = _invalid_reference("The evidence reference is invalid.")
        else:
            error = _error(
                "evidence_unavailable", "The requested evidence is unavailable."
            )
        return BatchResult.failure(index, error)

    @staticmethod
    def _node_by_id(sidecar: Mapping[str, Any], node_id: str) -> dict[str, Any]:
        for node in sidecar.get("nodes", ()):
            if isinstance(node, Mapping) and node.get("node_id") == node_id:
                return deepcopy(dict(node))
        raise _error(
            "unknown_node",
            "The node is not present in the active document.",
            node_id=node_id,
        )

    @staticmethod
    def _markdown_subtree_end(
        sidecar: Mapping[str, Any], node: Mapping[str, Any]
    ) -> int | None:
        node_id = node.get("node_id")
        nodes = [item for item in sidecar.get("nodes", ()) if isinstance(item, Mapping)]
        children: dict[object, list[Mapping[str, Any]]] = {}
        for item in nodes:
            children.setdefault(item.get("parent_id"), []).append(item)
        ends: list[int] = []
        stack = [node]
        seen: set[object] = set()
        while stack:
            current = stack.pop()
            current_id = current.get("node_id")
            if current_id in seen:
                continue
            seen.add(current_id)
            value = current.get("line_end")
            if isinstance(value, int) and not isinstance(value, bool):
                ends.append(value)
            stack.extend(children.get(current_id, ()))
        if node_id is None or not ends:
            return None
        return max(ends)

    def get_node_evidence_refs(
        self, node_refs: Sequence[NodeRef | Mapping[str, object]]
    ) -> list[BatchResult[dict[str, Any]]]:
        """Convert each NodeRef into content-free evidence identities."""

        values = _validate_batch(node_refs, "node_refs")
        results: list[BatchResult[dict[str, Any]]] = []
        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            for index, value in enumerate(values):
                try:
                    ref = _coerce_ref(value, NodeRef)
                    record, document = self._active_document(
                        snapshot,
                        records,
                        doc_id=ref.doc_id,
                        revision=ref.document_revision,
                    )
                    sidecar = self._sidecar(record, document)
                    node = self._node_by_id(sidecar, ref.node_id)
                    if record.document_type == "pdf":
                        start = node.get("start_index")
                        end = node.get("end_index")
                        page_refs: list[dict[str, object]] = []
                        if isinstance(start, int) and not isinstance(start, bool) and isinstance(end, int) and not isinstance(end, bool):
                            if start < 1 or end < start:
                                raise _error(
                                    "evidence_unavailable",
                                    "The node has an invalid PDF page locator.",
                                    doc_id=ref.doc_id,
                                    node_id=ref.node_id,
                                )
                            page_count = document.get("page_count")
                            if not isinstance(page_count, int) or isinstance(
                                page_count, bool
                            ):
                                pages = document.get("pages")
                                page_count = (
                                    len(pages)
                                    if isinstance(pages, Sequence)
                                    and not isinstance(pages, (str, bytes))
                                    else None
                                )
                            if isinstance(page_count, int) and end > page_count:
                                raise _error(
                                    "evidence_unavailable",
                                    "The node PDF locator exceeds the active document.",
                                    doc_id=ref.doc_id,
                                    node_id=ref.node_id,
                                )
                            page_refs = [
                                PageRef(
                                    doc_id=ref.doc_id,
                                    document_revision=ref.document_revision,
                                    physical_page=page,
                                ).to_dict()
                                for page in range(start, end + 1)
                            ]
                        asset_refs: list[dict[str, object]] = []
                        seen_assets: set[str] = set()
                        for visual in node.get("visual_refs", ()):
                            if not isinstance(visual, Mapping):
                                continue
                            asset_id = visual.get("asset_id")
                            if (
                                not isinstance(asset_id, str)
                                or _ASSET_ID_RE.fullmatch(asset_id) is None
                                or asset_id in seen_assets
                            ):
                                continue
                            seen_assets.add(asset_id)
                            asset_refs.append(
                                ExtractedAssetRef(
                                    doc_id=ref.doc_id,
                                    document_revision=ref.document_revision,
                                    asset_id=asset_id,
                                ).to_dict()
                            )
                        result = {
                            **ref.to_dict(),
                            "page_refs": page_refs,
                            "extracted_asset_refs": asset_refs,
                        }
                    else:
                        start_line = node.get("line_start")
                        end_line = self._markdown_subtree_end(sidecar, node)
                        line_range = None
                        if (
                            isinstance(start_line, int)
                            and not isinstance(start_line, bool)
                            and isinstance(end_line, int)
                            and not isinstance(end_line, bool)
                        ):
                            line_count = document.get("line_count")
                            if (
                                isinstance(line_count, int)
                                and not isinstance(line_count, bool)
                                and end_line > line_count
                            ):
                                raise _error(
                                    "evidence_unavailable",
                                    "The node line locator exceeds the active document.",
                                    doc_id=ref.doc_id,
                                    node_id=ref.node_id,
                                )
                            line_range = LineRangeRef(
                                doc_id=ref.doc_id,
                                document_revision=ref.document_revision,
                                start_line=start_line,
                                end_line=end_line,
                            ).to_dict()
                        result = {**ref.to_dict(), "line_range": line_range}
                    results.append(BatchResult.success(index, result))
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        raise
                    results.append(self._failure(index, exc))
        return results

    def get_line_ranges(
        self, line_range_refs: Sequence[LineRangeRef | Mapping[str, object]]
    ) -> list[BatchResult[dict[str, Any]]]:
        """Read exact Markdown source lines for each active LineRangeRef."""

        values = _validate_batch(line_range_refs, "line_range_refs")
        results: list[BatchResult[dict[str, Any]]] = []
        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            for index, value in enumerate(values):
                try:
                    ref = _coerce_ref(value, LineRangeRef)
                    record, _document = self._active_document(
                        snapshot,
                        records,
                        doc_id=ref.doc_id,
                        revision=ref.document_revision,
                    )
                    if record.document_type != "md":
                        raise _error(
                            "line_range_unavailable",
                            "Line ranges are only available for Markdown documents.",
                            doc_id=ref.doc_id,
                        )
                    try:
                        source_text = self._source_bytes(record, _document).decode(
                            "utf-8"
                        )
                    except UnicodeDecodeError as exc:
                        raise _error(
                            "evidence_unavailable",
                            "The Markdown source is not valid UTF-8.",
                            doc_id=ref.doc_id,
                        ) from exc
                    # Markdown parsing defines line_count as newline_count + 1,
                    # so a trailing newline represents one final empty line.
                    lines = source_text.replace("\r\n", "\n").replace(
                        "\r", "\n"
                    ).split("\n")
                    if ref.end_line > len(lines):
                        raise _error(
                            "line_range_unavailable",
                            "The requested line range is outside the Markdown document.",
                            doc_id=ref.doc_id,
                        )
                    selected = lines[ref.start_line - 1 : ref.end_line]
                    result = {
                        "line_range_ref": ref.to_dict(),
                        "blocks": [
                            {
                                "content_type": "text",
                                "line_start": line_number,
                                "line_end": line_number,
                                "text": text,
                            }
                            for line_number, text in enumerate(
                                selected, start=ref.start_line
                            )
                        ],
                        "text": "\n".join(selected),
                    }
                    results.append(BatchResult.success(index, result))
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        raise
                    results.append(self._failure(index, exc))
        return results

    @staticmethod
    def _normalize_include(include: Sequence[str] | None) -> set[str]:
        if include is None:
            return {"text", "blocks", "assets"}
        if isinstance(include, (str, bytes)) or not isinstance(include, Sequence):
            raise _error(
                "invalid_include", "include may contain text, blocks, and assets."
            )
        values = list(include)
        if not values or any(not isinstance(item, str) for item in values):
            raise _error(
                "invalid_include", "include may contain text, blocks, and assets."
            )
        selected = set(values)
        if selected - {
            "text",
            "blocks",
            "assets",
        }:
            raise _error(
                "invalid_include", "include may contain text, blocks, and assets."
            )
        return selected

    @staticmethod
    def _page_projection(
        document: Mapping[str, Any], ref: PageRef, include: set[str]
    ) -> dict[str, Any]:
        pages = document.get("pages")
        if not isinstance(pages, Sequence) or isinstance(pages, (str, bytes)):
            pages = []
        page = next(
            (
                item
                for item in pages
                if isinstance(item, Mapping)
                and item.get("page") == ref.physical_page
            ),
            None,
        )
        if page is None:
            raise _error(
                "page_unavailable",
                "The requested page is outside the PDF document.",
                doc_id=ref.doc_id,
                physical_page=ref.physical_page,
            )
        raw_text = page.get("content", "")
        if raw_text is None:
            text = ""
        elif isinstance(raw_text, str):
            text = raw_text
        else:
            raise _error(
                "page_unavailable",
                "The parsed page content is invalid.",
                doc_id=ref.doc_id,
                physical_page=ref.physical_page,
            )
        result: dict[str, Any] = {"page_ref": ref.to_dict()}
        if "text" in include:
            result["text"] = text
        raw_blocks = document.get("parsed_blocks")
        blocks = [
            _safe_parsed_block(block)
            for block in raw_blocks
            if isinstance(block, Mapping) and block.get("page") == ref.physical_page
        ] if isinstance(raw_blocks, Sequence) and not isinstance(raw_blocks, (str, bytes)) else []
        blocks = [block for block in blocks if isinstance(block, dict)]
        if not blocks:
            blocks = [
                {
                    "page": ref.physical_page,
                    "block_id": f"p{ref.physical_page:04d}-b0001",
                    "content_type": "text",
                    "text": text,
                }
            ]
        if "blocks" in include:
            result["blocks"] = blocks
        if "assets" in include:
            seen: set[str] = set()
            asset_refs = []
            asset_sources: list[Mapping[str, Any]] = [*blocks]
            parsed_assets = document.get("parsed_assets")
            if isinstance(parsed_assets, Sequence) and not isinstance(
                parsed_assets, (str, bytes)
            ):
                asset_sources.extend(
                    item
                    for item in parsed_assets
                    if isinstance(item, Mapping)
                    and item.get("page") == ref.physical_page
                )
            for item in asset_sources:
                asset_id = item.get("asset_id")
                if (
                    not isinstance(asset_id, str)
                    or _ASSET_ID_RE.fullmatch(asset_id) is None
                    or asset_id in seen
                ):
                    continue
                seen.add(asset_id)
                asset_refs.append(
                    ExtractedAssetRef(
                        doc_id=ref.doc_id,
                        document_revision=ref.document_revision,
                        asset_id=asset_id,
                    ).to_dict()
                )
            result["asset_refs"] = asset_refs
        return result

    def get_parsed_pages(
        self,
        page_refs: Sequence[PageRef | Mapping[str, object]],
        include: Sequence[str] | None = None,
    ) -> list[BatchResult[dict[str, Any]]]:
        """Read parsed PDF text, blocks, and asset identities without rendering."""

        values = _validate_batch(page_refs, "page_refs")
        selected = self._normalize_include(include)
        results: list[BatchResult[dict[str, Any]]] = []
        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            for index, value in enumerate(values):
                try:
                    ref = _coerce_ref(value, PageRef)
                    record, document = self._active_document(
                        snapshot,
                        records,
                        doc_id=ref.doc_id,
                        revision=ref.document_revision,
                    )
                    if record.document_type != "pdf":
                        raise _error(
                            "page_unavailable",
                            "Parsed pages are only available for PDF documents.",
                            doc_id=ref.doc_id,
                        )
                    result = self._page_projection(document, ref, selected)
                    results.append(BatchResult.success(index, result))
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        raise
                    results.append(self._failure(index, exc))
        return results

    def get_extracted_assets(
        self,
        asset_refs: Sequence[ExtractedAssetRef | Mapping[str, object]],
    ) -> list[BatchResult[dict[str, Any]]]:
        """Read parser-extracted asset bytes and path-free metadata."""

        values = _validate_batch(asset_refs, "asset_refs")
        results: list[BatchResult[dict[str, Any]]] = []
        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            for index, value in enumerate(values):
                try:
                    ref = _coerce_ref(value, ExtractedAssetRef)
                    if _ASSET_ID_RE.fullmatch(ref.asset_id) is None:
                        raise _invalid_reference("asset_id is invalid")
                    record, _document = self._active_document(
                        snapshot,
                        records,
                        doc_id=ref.doc_id,
                        revision=ref.document_revision,
                    )
                    if record.document_type != "pdf":
                        raise _error(
                            "asset_unavailable",
                            "Parser-extracted assets are only available for PDF documents.",
                            doc_id=ref.doc_id,
                        )
                    try:
                        metadata, payload = read_asset(
                            self._asset_root(record), ref.asset_id
                        )
                    except (FileNotFoundError, OSError, TypeError, ValueError) as exc:
                        raise _error(
                            "asset_unavailable",
                            "The parser-extracted asset is unavailable.",
                            doc_id=ref.doc_id,
                            asset_id=ref.asset_id,
                        ) from exc
                    safe_metadata = _safe_public_value(
                        metadata, strip_path_values=True
                    )
                    if not isinstance(safe_metadata, dict):
                        safe_metadata = {}
                    media_type = safe_metadata.get("media_type")
                    if not isinstance(media_type, str) or not media_type.strip():
                        media_type = "application/octet-stream"
                    result = {
                        "asset_ref": ref.to_dict(),
                        "media_type": media_type,
                        "metadata": safe_metadata,
                        "data_base64": base64.b64encode(payload).decode("ascii"),
                    }
                    results.append(BatchResult.success(index, result))
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        raise
                    results.append(self._failure(index, exc))
        return results

    def get_rendered_pages(
        self, page_refs: Sequence[PageRef | Mapping[str, object]]
    ) -> list[BatchResult[dict[str, Any]]]:
        """Render complete PDF pages with the deterministic PNG/200 DPI profile."""

        values = _validate_batch(page_refs, "page_refs")
        results: list[BatchResult[dict[str, Any]]] = []
        with self._write_lock:
            snapshot = self._snapshot()
            records = self._record_map(snapshot)
            for index, value in enumerate(values):
                try:
                    ref = _coerce_ref(value, PageRef)
                    record, document = self._active_document(
                        snapshot,
                        records,
                        doc_id=ref.doc_id,
                        revision=ref.document_revision,
                    )
                    if record.document_type != "pdf":
                        raise _error(
                            "render_unavailable",
                            "Rendered pages are only available for PDF documents.",
                            doc_id=ref.doc_id,
                        )
                    self._page_projection(document, ref, {"text"})
                    try:
                        rendered = render_pdf_page_bytes(
                            self._source_bytes(record, document),
                            ref.physical_page,
                            dpi=IMAGE_DPI,
                        )
                    except PageRenderError as exc:
                        raise _error(
                            "render_unavailable",
                            "The requested PDF page could not be rendered.",
                            doc_id=ref.doc_id,
                            physical_page=ref.physical_page,
                        ) from exc
                    rendered_ref = RenderedPageRef(
                        doc_id=ref.doc_id,
                        document_revision=ref.document_revision,
                        physical_page=ref.physical_page,
                        render_profile=RENDER_PROFILE,
                    )
                    data = rendered.get("data")
                    if not isinstance(data, (bytes, bytearray, memoryview)):
                        raise _error(
                            "render_unavailable",
                            "The page renderer returned invalid image data.",
                            doc_id=ref.doc_id,
                            physical_page=ref.physical_page,
                        )
                    result = {
                        "page_ref": ref.to_dict(),
                        "rendered_page_ref": rendered_ref.to_dict(),
                        "media_type": "image/png",
                        "format": IMAGE_FORMAT,
                        "dpi": IMAGE_DPI,
                        "render_profile": RENDER_PROFILE,
                        "cached": bool(rendered.get("cached", False)),
                        "data_base64": base64.b64encode(bytes(data)).decode("ascii"),
                    }
                    results.append(BatchResult.success(index, result))
                except BaseException as exc:
                    if not isinstance(exc, Exception):
                        raise
                    results.append(self._failure(index, exc))
        return results


__all__ = ["EvidenceService"]

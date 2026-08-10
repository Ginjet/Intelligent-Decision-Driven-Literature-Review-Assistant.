"""Synchronous document lifecycle orchestration.

The service owns the prepare/commit boundary for one document mutation.  Parsers
and index coordinators only write into the store-owned staging transaction;
``StagingArea.publish`` is the sole operation that changes live workspace data.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import inspect
import logging
from pathlib import Path
import re
import tempfile
from threading import RLock
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from index_tree.domain.errors import PageIndexError
from index_tree.domain.models import (
    DocumentDelta,
    DocumentRecord,
    ParsedDocument,
    PreparedIndexes,
    UploadedDocument,
)
from index_tree.infrastructure.assets import publish_asset_staging
from index_tree.infrastructure.search.sidecar import (
    build_search_sidecar,
    validate_search_sidecar,
)
from index_tree.infrastructure.workspace_store import StagingArea, WorkspaceStore


DocumentType = Literal["pdf", "md"]
_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SUFFIX_TO_TYPE: dict[str, DocumentType] = {
    ".pdf": "pdf",
    ".md": "md",
    ".markdown": "md",
}
_INDEX_SLOTS = {
    "bm25_relative_path": "bm25",
    "embedding_cache_relative_path": "embeddings",
    "faiss_relative_path": "faiss",
}


class DocumentParser(Protocol):
    """Parser port used by :class:`DocumentService` and deterministic fakes."""

    def parse(
        self,
        upload: UploadedDocument,
        *,
        doc_id: str,
        assets_root: Path | None = None,
    ) -> ParsedDocument:
        """Parse one immutable upload into a typed document projection."""

        ...


class IndexCoordinator(Protocol):
    """Prepare derived indexes inside a document transaction."""

    def prepare(
        self,
        current: list[dict[str, Any]],
        delta: DocumentDelta,
        staging: StagingArea,
    ) -> PreparedIndexes:
        """Write derived index snapshots below ``staging``."""

        ...

    def validate(self, prepared: PreparedIndexes) -> None:
        """Validate staged resources without changing live disk or memory state."""

        ...


@dataclass(frozen=True, slots=True)
class DocumentMutationResult:
    """Typed result returned by add/update/delete before API serialization."""

    action: Literal["add", "update", "delete"]
    doc_id: str
    document_revision: str
    document_type: DocumentType
    doc_name: str
    changed: bool
    previous_revision: str | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.action not in {"add", "update", "delete"}:
            raise ValueError("action must be add, update, or delete")
        if _DOC_ID_RE.fullmatch(self.doc_id) is None:
            raise ValueError("doc_id must be a safe identifier")
        if self.document_type not in {"pdf", "md"}:
            raise ValueError("document_type must be pdf or md")
        if not self.doc_name.strip():
            raise ValueError("doc_name must be non-empty")
        object.__setattr__(self, "diagnostics", deepcopy(dict(self.diagnostics)))

    def to_dict(self) -> dict[str, Any]:
        result = {
            "action": self.action,
            "doc_id": self.doc_id,
            "document_revision": self.document_revision,
            "document_type": self.document_type,
            "doc_name": self.doc_name,
            "changed": self.changed,
            "previous_revision": self.previous_revision,
            "diagnostics": deepcopy(dict(self.diagnostics)),
        }
        return result


def _error(code: str, message: str, **details: Any) -> PageIndexError:
    return PageIndexError(code, message, details or None)


def _is_mapping(value: object) -> bool:
    return isinstance(value, Mapping)


def _as_dict(value: Mapping[str, Any], field_name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("document_parse_failed", f"Parser returned invalid {field_name}.")
    return deepcopy(dict(value))


def _source_hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


class DocumentService:
    """Synchronously add, replace, and remove current workspace documents."""

    def __init__(
        self,
        workspace: WorkspaceStore,
        parser: DocumentParser,
        indexes: IndexCoordinator,
    ) -> None:
        if not isinstance(workspace, WorkspaceStore):
            raise TypeError("workspace must be a WorkspaceStore")
        if not callable(getattr(parser, "parse", None)):
            raise TypeError("parser must provide parse(upload)")
        if not callable(getattr(indexes, "prepare", None)):
            raise TypeError("indexes must provide prepare(current, delta, staging)")
        self.workspace = workspace
        self.parser = parser
        self.indexes = indexes
        self._write_lock = getattr(workspace, "write_lock", None) or RLock()

    @staticmethod
    def _document_type(upload: UploadedDocument, mode: str) -> DocumentType:
        if mode not in {"auto", "pdf", "md"}:
            raise _error("invalid_request", "mode must be auto, pdf, or md.")
        detected = _SUFFIX_TO_TYPE.get(Path(upload.filename).suffix.casefold())
        if detected is None:
            raise _error(
                "invalid_request",
                "The upload filename must end in .pdf, .md, or .markdown.",
            )
        if mode != "auto" and mode != detected:
            raise _error(
                "invalid_request",
                "The upload filename does not match the requested document mode.",
            )
        return detected

    @staticmethod
    def _validate_upload(upload: UploadedDocument) -> None:
        if not isinstance(upload, UploadedDocument):
            raise _error("invalid_request", "upload must be an UploadedDocument.")

    @staticmethod
    def _new_doc_id(existing: Sequence[DocumentRecord]) -> str:
        folded = {record.doc_id.casefold() for record in existing}
        for _ in range(8):
            candidate = "doc_" + uuid4().hex
            if _DOC_ID_RE.fullmatch(candidate) and candidate.casefold() not in folded:
                return candidate
        raise _error(
            "document_update_failed", "Could not allocate a unique document ID."
        )

    def _parse(
        self,
        upload: UploadedDocument,
        *,
        document_type: DocumentType,
        doc_id: str,
        assets_root: Path | None = None,
    ) -> ParsedDocument:
        try:
            parsed = self.parser.parse(
                upload,
                doc_id=doc_id,
                assets_root=assets_root,
            )
        except PageIndexError:
            raise
        except Exception as exc:
            logging.exception(
                "document_parse_failed doc_id=%s error_type=%s error=%s",
                doc_id,
                type(exc).__name__,
                " ".join(str(exc).split())[:1000],
            )
            raise _error(
                "document_parse_failed",
                f"Failed to parse document: {exc}",
                doc_id=doc_id,
            ) from exc
        if not isinstance(parsed, ParsedDocument):
            raise _error(
                "document_parse_failed",
                "Parser must return ParsedDocument.",
                doc_id=doc_id,
            )
        if parsed.document_type != document_type:
            raise _error(
                "document_parse_failed",
                "Parser document type does not match the upload.",
                doc_id=doc_id,
            )
        if _SHA256_RE.fullmatch(parsed.document_revision) is None:
            raise _error(
                "document_parse_failed",
                "Parser returned an invalid document revision.",
                doc_id=doc_id,
            )
        return parsed

    @staticmethod
    def _canonical_payload(
        parsed: ParsedDocument,
        *,
        doc_id: str,
        document_type: DocumentType,
        source_hash: str,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        parsed_value = parsed.to_dict()
        raw_sidecar = _as_dict(parsed_value["sidecar"], "sidecar")
        document = _as_dict(parsed_value["document"], "document")

        existing_doc_id = raw_sidecar.get("doc_id")
        if existing_doc_id is not None and existing_doc_id != doc_id:
            raise _error(
                "document_parse_failed",
                "Parser sidecar has a conflicting document identity.",
                doc_id=doc_id,
            )
        existing_revision = raw_sidecar.get("document_revision")
        if (
            existing_revision is not None
            and existing_revision != parsed.document_revision
        ):
            raise _error(
                "document_parse_failed",
                "Parser sidecar revision does not match the parsed document.",
                doc_id=doc_id,
            )
        existing_source_hash = raw_sidecar.get("source_content_hash")
        if existing_source_hash is not None and existing_source_hash != source_hash:
            raise _error(
                "document_parse_failed",
                "Parser sidecar source hash does not match the upload.",
                doc_id=doc_id,
            )
        existing_type = document.get("type")
        if existing_type is not None and str(existing_type).casefold() != document_type:
            raise _error(
                "document_parse_failed",
                "Parser document type does not match the upload.",
                doc_id=doc_id,
            )
        existing_revision = document.get("document_revision")
        if (
            existing_revision is not None
            and existing_revision != parsed.document_revision
        ):
            raise _error(
                "document_parse_failed",
                "Parser document revision does not match its typed result.",
                doc_id=doc_id,
            )
        document.update(
            {
                "doc_id": doc_id,
                "type": document_type,
                "doc_name": parsed.doc_name,
                "source_content_hash": source_hash,
            }
        )

        try:
            validate_search_sidecar(raw_sidecar)
        except (TypeError, ValueError) as exc:
            raise _error(
                "document_parse_failed",
                f"Parser returned an invalid search sidecar: {exc}",
                doc_id=doc_id,
            ) from exc

        try:
            sidecar = build_search_sidecar(doc_id, document, source_hash=source_hash)
            validate_search_sidecar(sidecar)
        except (KeyError, TypeError, ValueError) as exc:
            raise _error(
                "document_parse_failed",
                f"Could not build a valid search sidecar: {exc}",
                doc_id=doc_id,
            ) from exc
        if raw_sidecar != sidecar:
            raise _error(
                "document_parse_failed",
                "Parser search sidecar does not match the canonical projection.",
                doc_id=doc_id,
            )

        revision = sidecar["document_revision"]
        document["document_revision"] = revision
        document["search_sidecar"] = sidecar
        return document, sidecar, revision

    def _current_sidecars(self) -> list[dict[str, Any]]:
        sidecars: list[dict[str, Any]] = []
        for record in sorted(
            self.workspace.list_documents(), key=lambda item: item.doc_id
        ):
            document = self.workspace.load_document(record.doc_id)
            candidate = document.get("search_sidecar")
            if not _is_mapping(candidate):
                raise _error(
                    "document_update_failed",
                    "Current document search sidecar is unavailable.",
                    doc_id=record.doc_id,
                )
            sidecar = deepcopy(dict(cast(Mapping[str, Any], candidate)))
            try:
                validate_search_sidecar(sidecar)
            except (TypeError, ValueError) as exc:
                raise _error(
                    "document_update_failed",
                    f"Current document search sidecar is invalid: {exc}",
                    doc_id=record.doc_id,
                ) from exc
            canonical_document = deepcopy(document)
            canonical_document.pop("search_sidecar", None)
            canonical_document.pop("document_revision", None)
            source_hash = canonical_document.get("source_content_hash")
            try:
                canonical_sidecar = build_search_sidecar(
                    record.doc_id,
                    canonical_document,
                    source_hash=source_hash,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise _error(
                    "document_update_failed",
                    f"Current document search sidecar cannot be rebuilt: {exc}",
                    doc_id=record.doc_id,
                ) from exc
            if sidecar != canonical_sidecar:
                raise _error(
                    "document_update_failed",
                    "Current document search sidecar is not canonical.",
                    doc_id=record.doc_id,
                )
            if sidecar.get("doc_id") != record.doc_id:
                raise _error(
                    "document_update_failed",
                    "Current document search sidecar has a conflicting identity.",
                    doc_id=record.doc_id,
                )
            if sidecar.get("document_revision") != record.document_revision:
                raise _error(
                    "document_update_failed",
                    "Current document search sidecar is stale.",
                    doc_id=record.doc_id,
                )
            sidecars.append(sidecar)
        return sidecars

    @staticmethod
    def _sidecars_with_delta(
        current: list[dict[str, Any]], delta: DocumentDelta
    ) -> list[dict[str, Any]]:
        remaining = [item for item in current if item.get("doc_id") != delta.doc_id]
        if delta.sidecar is not None:
            remaining.append(deepcopy(dict(delta.sidecar)))
        return sorted(remaining, key=lambda item: str(item.get("doc_id", "")))

    @staticmethod
    def _find_sidecar(current: list[dict[str, Any]], doc_id: str) -> dict[str, Any]:
        for item in current:
            if item.get("doc_id") == doc_id:
                return deepcopy(item)
        raise _error("unknown_document", "The document does not exist.", doc_id=doc_id)

    @staticmethod
    def _register_prepared_indexes(
        staging: StagingArea,
        prepared: PreparedIndexes,
    ) -> None:
        root = staging.index_staging_root.resolve()
        for field_name, slot_name in _INDEX_SLOTS.items():
            value = getattr(prepared, field_name)
            if value is None:
                continue
            raw = str(value).replace("\\", "/")
            path = Path(raw)
            if path.is_absolute() or any(
                part in {"", ".", ".."} for part in path.parts
            ):
                raise _error(
                    "index_update_failed",
                    f"Prepared {slot_name} path is outside the staging transaction.",
                )
            if path.name != slot_name:
                raise _error(
                    "index_update_failed",
                    f"Prepared index path must end in {slot_name!r}.",
                )
            prepared_path = root / slot_name
            if not prepared_path.exists():
                raise _error(
                    "index_update_failed",
                    f"Prepared {slot_name} index is missing from staging.",
                )
            try:
                prepared_path.resolve().relative_to(root)
            except ValueError as exc:
                raise _error(
                    "index_update_failed",
                    f"Prepared {slot_name} index escapes staging.",
                ) from exc
            staging.prepare_index(slot_name)

    @staticmethod
    def _discard(
        staging: StagingArea | None, error: BaseException | None = None
    ) -> None:
        if staging is None:
            return
        try:
            staging.discard()
        except BaseException as cleanup_error:
            if error is not None:
                error.add_note(
                    "document staging cleanup failed: "
                    f"{type(cleanup_error).__name__}: {cleanup_error}"
                )
            if not isinstance(cleanup_error, Exception):
                raise

    @staticmethod
    def _stage_supports_snapshot(method: object) -> bool:
        try:
            signature = inspect.signature(method)
        except (TypeError, ValueError):
            return False
        return "snapshot_token" in signature.parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )

    def _snapshot_token(self) -> object | None:
        snapshot = getattr(self.workspace, "snapshot", None)
        if not callable(snapshot):
            return None
        try:
            value = snapshot()
        except Exception as exc:
            raise _error(
                "document_update_failed", f"Failed to snapshot workspace: {exc}"
            ) from exc
        return getattr(value, "corpus_token", value)

    def _stage_document(
        self,
        document: DocumentRecord | str | None,
        snapshot_token: object | None,
    ) -> StagingArea:
        stage = self.workspace.stage
        if snapshot_token is not None and self._stage_supports_snapshot(stage):
            return cast(StagingArea, stage(document, snapshot_token=snapshot_token))
        return cast(StagingArea, stage(document))

    def _stage_delete(self, doc_id: str, snapshot_token: object | None) -> StagingArea:
        stage_delete = self.workspace.stage_delete
        if snapshot_token is not None and self._stage_supports_snapshot(stage_delete):
            return cast(
                StagingArea, stage_delete(doc_id, snapshot_token=snapshot_token)
            )
        return cast(StagingArea, stage_delete(doc_id))

    def _prepare_indexes(
        self,
        current: list[dict[str, Any]],
        delta: DocumentDelta,
        staging: StagingArea,
    ) -> PreparedIndexes:
        try:
            prepared = self.indexes.prepare(current, delta, staging)
            if not isinstance(prepared, PreparedIndexes):
                raise TypeError("IndexCoordinator.prepare must return PreparedIndexes")
            self._register_prepared_indexes(staging, prepared)
            validate = getattr(self.indexes, "validate", None)
            if callable(validate):
                validate(prepared)
            return prepared
        except PageIndexError:
            raise
        except Exception as exc:
            raise _error(
                "index_update_failed",
                f"Failed to prepare document indexes: {exc}",
                doc_id=delta.doc_id,
            ) from exc

    def _publish(
        self,
        staging: StagingArea,
        *,
        delta: DocumentDelta,
        action: Literal["add", "update", "delete"],
    ) -> None:
        try:
            staging.publish()
        except PageIndexError:
            raise
        except Exception as exc:
            raise _error(
                "document_update_failed",
                f"Failed to publish {action} document change: {exc}",
                doc_id=delta.doc_id,
            ) from exc

    def _clear_parse_checkpoint(self, upload: UploadedDocument) -> None:
        clear_checkpoint = getattr(self.parser, "clear_checkpoint", None)
        if not callable(clear_checkpoint):
            return
        try:
            clear_checkpoint(upload)
        except Exception as exc:
            logging.warning(
                "parse_checkpoint_cleanup_failed error_type=%s error=%s",
                type(exc).__name__,
                " ".join(str(exc).split())[:1000],
            )

    def add(
        self, upload: UploadedDocument, *, mode: str = "auto"
    ) -> DocumentMutationResult:
        self._validate_upload(upload)
        document_type = self._document_type(upload, mode)
        with self._write_lock:
            existing = self.workspace.list_documents()
            doc_id = self._new_doc_id(existing)
        source_hash = _source_hash(upload.content)
        staging: StagingArea | None = None
        prepared: PreparedIndexes | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="pageindex-add-") as temp_dir:
                assets_root = (
                    Path(temp_dir) / "assets" if document_type == "pdf" else None
                )
                parsed = self._parse(
                    upload,
                    document_type=document_type,
                    doc_id=doc_id,
                    assets_root=assets_root,
                )
                document, sidecar, revision = self._canonical_payload(
                    parsed,
                    doc_id=doc_id,
                    document_type=document_type,
                    source_hash=source_hash,
                )
                record = DocumentRecord(
                    doc_id=doc_id,
                    document_revision=revision,
                    document_type=document_type,
                    doc_name=parsed.doc_name,
                    source_relative_path=f"documents/{doc_id}/source.{document_type}",
                    document_relative_path=f"documents/{doc_id}/document.json",
                )
                with self._write_lock:
                    staging = self._stage_document(None, self._snapshot_token())
                    staging.write_source(upload.content)
                    if assets_root is not None and assets_root.is_dir():
                        publish_asset_staging(
                            assets_root,
                            staging.assets_staging_root,
                            assets=document.get("parsed_assets"),
                        )
                    staging.bind_record(record)
                    staging.write_document(document)
                    current = self._current_sidecars()
                    delta = DocumentDelta(
                        action="add",
                        doc_id=doc_id,
                        document_revision=record.document_revision,
                        sidecar=sidecar,
                    )
                    prepared = self._prepare_indexes(current, delta, staging)
                    self._publish(staging, delta=delta, action="add")
                    self._clear_parse_checkpoint(upload)
                return DocumentMutationResult(
                    action="add",
                    doc_id=record.doc_id,
                    document_revision=record.document_revision,
                    document_type=record.document_type,
                    doc_name=record.doc_name,
                    changed=True,
                    diagnostics=prepared.to_dict()["diagnostics"],
                )
        except PageIndexError as exc:
            self._discard(staging, exc)
            raise
        except Exception as exc:
            self._discard(staging, exc)
            raise _error(
                "document_update_failed",
                f"Failed to add document: {exc}",
                doc_id=doc_id,
            ) from exc
        except BaseException as exc:
            self._discard(staging, exc)
            raise

    def update(
        self,
        doc_id: str,
        upload: UploadedDocument,
        *,
        mode: str = "auto",
    ) -> DocumentMutationResult:
        self._validate_upload(upload)
        if not isinstance(doc_id, str) or _DOC_ID_RE.fullmatch(doc_id) is None:
            raise _error("invalid_request", "doc_id must be a safe identifier.")
        with self._write_lock:
            try:
                current_record = self.workspace.get_document_record(doc_id)
            except KeyError as exc:
                raise _error(
                    "unknown_document", "The document does not exist.", doc_id=doc_id
                ) from exc
            document_type = self._document_type(upload, mode)
            if document_type != current_record.document_type:
                raise _error(
                    "invalid_request",
                    "Document type cannot change during update.",
                    doc_id=doc_id,
                )
            current = self._current_sidecars()
            previous_sidecar = self._find_sidecar(current, doc_id)
            current_source = self.workspace.load_source(doc_id)
            if current_source == upload.content:
                return DocumentMutationResult(
                    action="update",
                    doc_id=current_record.doc_id,
                    document_revision=current_record.document_revision,
                    document_type=current_record.document_type,
                    doc_name=current_record.doc_name,
                    changed=False,
                    previous_revision=current_record.document_revision,
                )

            source_hash = _source_hash(upload.content)
            staging: StagingArea | None = None
            try:
                staging = self._stage_document(doc_id, self._snapshot_token())
                staging.write_source(upload.content)
                parsed = self._parse(
                    upload,
                    document_type=document_type,
                    doc_id=doc_id,
                    assets_root=(
                        staging.assets_staging_root
                        if document_type == "pdf"
                        else None
                    ),
                )
                document, sidecar, revision = self._canonical_payload(
                    parsed,
                    doc_id=doc_id,
                    document_type=document_type,
                    source_hash=source_hash,
                )
                if revision == current_record.document_revision:
                    raise _error(
                        "document_parse_failed",
                        "Changed source content produced the active revision.",
                        doc_id=doc_id,
                    )
                record = DocumentRecord(
                    doc_id=doc_id,
                    document_revision=revision,
                    document_type=document_type,
                    doc_name=parsed.doc_name,
                    source_relative_path=current_record.source_relative_path,
                    document_relative_path=current_record.document_relative_path,
                )
                staging.bind_record(record)
                staging.write_document(document)
                delta = DocumentDelta(
                    action="update",
                    doc_id=doc_id,
                    previous_revision=current_record.document_revision,
                    document_revision=record.document_revision,
                    previous_sidecar=previous_sidecar,
                    sidecar=sidecar,
                )
                prepared = self._prepare_indexes(current, delta, staging)
                self._publish(staging, delta=delta, action="update")
                self._clear_parse_checkpoint(upload)
                return DocumentMutationResult(
                    action="update",
                    doc_id=record.doc_id,
                    document_revision=record.document_revision,
                    document_type=record.document_type,
                    doc_name=record.doc_name,
                    changed=True,
                    previous_revision=current_record.document_revision,
                    diagnostics=prepared.to_dict()["diagnostics"],
                )
            except PageIndexError as exc:
                self._discard(staging, exc)
                raise
            except Exception as exc:
                self._discard(staging, exc)
                raise _error(
                    "document_update_failed",
                    f"Failed to update document: {exc}",
                    doc_id=doc_id,
                ) from exc
            except BaseException as exc:
                self._discard(staging, exc)
                raise

    def delete(self, doc_id: str) -> DocumentMutationResult:
        if not isinstance(doc_id, str) or _DOC_ID_RE.fullmatch(doc_id) is None:
            raise _error("invalid_request", "doc_id must be a safe identifier.")
        with self._write_lock:
            try:
                current_record = self.workspace.get_document_record(doc_id)
            except KeyError as exc:
                raise _error(
                    "unknown_document", "The document does not exist.", doc_id=doc_id
                ) from exc
            current = self._current_sidecars()
            previous_sidecar = self._find_sidecar(current, doc_id)
            staging: StagingArea | None = None
            try:
                staging = self._stage_delete(doc_id, self._snapshot_token())
                delta = DocumentDelta(
                    action="delete",
                    doc_id=doc_id,
                    previous_revision=current_record.document_revision,
                    previous_sidecar=previous_sidecar,
                )
                prepared = self._prepare_indexes(current, delta, staging)
                self._publish(staging, delta=delta, action="delete")
                return DocumentMutationResult(
                    action="delete",
                    doc_id=current_record.doc_id,
                    document_revision=current_record.document_revision,
                    document_type=current_record.document_type,
                    doc_name=current_record.doc_name,
                    changed=True,
                    previous_revision=current_record.document_revision,
                    diagnostics=prepared.to_dict()["diagnostics"],
                )
            except PageIndexError as exc:
                self._discard(staging, exc)
                raise
            except Exception as exc:
                self._discard(staging, exc)
                raise _error(
                    "document_update_failed",
                    f"Failed to delete document: {exc}",
                    doc_id=doc_id,
                ) from exc
            except BaseException as exc:
                self._discard(staging, exc)
                raise


__all__ = [
    "DocumentMutationResult",
    "DocumentParser",
    "DocumentService",
    "IndexCoordinator",
]

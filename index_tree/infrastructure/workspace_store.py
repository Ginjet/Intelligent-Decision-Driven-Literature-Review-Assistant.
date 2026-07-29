from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from uuid import uuid4

from index_tree.domain.models import DocumentRecord, WorkspaceManifest


_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_INDEX_NAMES = ("bm25", "embeddings", "faiss")
_WINDOWS_RESERVED_NAMES = {
    "AUX",
    "CON",
    "NUL",
    "PRN",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    serialized = json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        indent=2,
        sort_keys=True,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialized + "\n", encoding="utf-8")


def _is_link_like(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(callable(is_junction) and is_junction())


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _cleanup_after_error(root: Path, error: BaseException) -> None:
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        return
    except OSError as cleanup_error:
        error.add_note(
            "workspace staging cleanup also failed: "
            f"{type(cleanup_error).__name__}: {cleanup_error}"
        )


def _cleanup_after_success(root: Path) -> None:
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        return
    except OSError as exc:
        warnings.warn(
            f"Published workspace data but could not clean staging {root}: {exc}",
            RuntimeWarning,
            stacklevel=2,
        )


class WorkspaceRecoveryError(RuntimeError):
    """A publish failed and at least one old target could not be restored."""

    def __init__(
        self,
        *,
        operation: str,
        doc_id: str,
        transaction_root: Path,
        publish_error: BaseException,
        rollback_errors: tuple[BaseException, ...],
    ) -> None:
        super().__init__(
            f"Workspace {operation} for {doc_id!r} requires recovery; "
            f"backups remain at {transaction_root}."
        )
        self.operation = operation
        self.doc_id = doc_id
        self.transaction_root = transaction_root
        self.publish_error = publish_error
        self.rollback_errors = rollback_errors


@dataclass(slots=True)
class _CommitOperation:
    label: str
    target: Path
    prepared: Path | None
    backup: Path
    old_move_intended: bool = False
    new_publish_intended: bool = False
    old_moved: bool = False
    new_published: bool = False


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    """An immutable manifest plus defensive document values for one corpus state."""

    manifest: WorkspaceManifest
    corpus_token: str
    _document_items: tuple[tuple[str, dict[str, Any]], ...] = field(repr=False)

    @property
    def records(self) -> tuple[DocumentRecord, ...]:
        return self.manifest.documents

    @property
    def documents(self) -> dict[str, dict[str, Any]]:
        return {
            doc_id: copy.deepcopy(document) for doc_id, document in self._document_items
        }

    def load_document(self, doc_id: str) -> dict[str, Any]:
        for current_doc_id, document in self._document_items:
            if current_doc_id == doc_id:
                return copy.deepcopy(document)
        raise KeyError(f"unknown document: {doc_id}")


class StagingArea:
    """A fixed-layout transaction for one managed document change."""

    def __init__(
        self,
        store: "WorkspaceStore",
        root: Path,
        *,
        expected_doc_id: str | None = None,
        expected_document_type: Literal["pdf", "md"] | None = None,
        expected_revision: str | None = None,
        expected_corpus_token: str,
        record: DocumentRecord | None = None,
        delete: bool = False,
    ) -> None:
        self._store = store
        self._root = root
        self._expected_doc_id = expected_doc_id
        self._expected_document_type = expected_document_type
        self._expected_revision = expected_revision
        self._expected_corpus_token = expected_corpus_token
        self._record = record
        self._delete = delete
        self._input_root = root / "input"
        self._prepared_root = root / "prepared"
        self._document_root = self._prepared_root / "document"
        self._indexes_root = self._prepared_root / "indexes"
        self._source_path = self._input_root / "source"
        self._prepared_indexes: dict[str, Path] = {}
        self._source_written = False
        self._document_written = False
        self._closed = False
        self._preserve_for_recovery = False
        self._input_root.mkdir(parents=True)
        self._document_root.mkdir(parents=True)

    @property
    def source_path(self) -> Path:
        """Return the fixed staged upload slot, never a caller-selected target."""
        self._require_open()
        return self._source_path

    @property
    def index_staging_root(self) -> Path:
        self._require_open()
        self._indexes_root.mkdir(parents=True, exist_ok=True)
        return self._indexes_root

    @property
    def snapshot_token(self) -> str:
        return self._expected_corpus_token

    @property
    def prepared_index_names(self) -> tuple[str, ...]:
        self._require_open()
        return tuple(name for name in _INDEX_NAMES if name in self._prepared_indexes)

    def has_prepared_index(self, name: str) -> bool:
        self._require_open()
        if name not in _INDEX_NAMES:
            raise ValueError(f"index name must be one of {_INDEX_NAMES}")
        return name in self._prepared_indexes

    @property
    def assets_staging_root(self) -> Path:
        self._require_open()
        path = self._document_root / "assets"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("staging area is closed")

    def bind_record(self, record: DocumentRecord) -> None:
        self._require_open()
        if self._delete:
            raise RuntimeError("delete staging cannot bind a new DocumentRecord")
        if self._record is not None and self._record != record:
            raise RuntimeError("staging area is already bound to a DocumentRecord")
        current_revision = self._store._validate_binding(
            record,
            expected_doc_id=self._expected_doc_id,
            expected_document_type=self._expected_document_type,
            expected_revision=self._expected_revision,
        )
        self._expected_doc_id = record.doc_id
        self._expected_document_type = record.document_type
        self._expected_revision = current_revision
        self._record = record

    def write_source(self, content: bytes) -> None:
        self._require_open()
        if self._delete:
            raise RuntimeError("delete staging does not accept source data")
        if not isinstance(content, bytes):
            raise TypeError("source content must be bytes")
        self._source_path.write_bytes(content)
        self._source_written = True

    def write_document(self, document: dict[str, Any]) -> None:
        self._require_open()
        if self._delete:
            raise RuntimeError("delete staging does not accept document data")
        if not isinstance(document, dict):
            raise TypeError("document must be a dictionary")
        _write_json(self._document_root / "document.json", document)
        self._document_written = True

    def prepare_index(self, name: str) -> Path:
        self._require_open()
        if name not in _INDEX_NAMES:
            raise ValueError(f"index name must be one of {_INDEX_NAMES}")
        path = self.index_staging_root / name
        path.mkdir(parents=True, exist_ok=True)
        self._prepared_indexes[name] = path
        return path

    def _materialize_source(self) -> None:
        if self._delete:
            return
        if self._record is None:
            raise RuntimeError("staging area requires a new DocumentRecord binding")
        suffix = ".pdf" if self._record.document_type == "pdf" else ".md"
        shutil.copyfile(self._source_path, self._document_root / f"source{suffix}")

    def publish(self) -> None:
        self._require_open()
        try:
            if not self._delete:
                if not self._source_written or not self._document_written:
                    raise RuntimeError("staging area requires source and document data")
                if self._record is None:
                    raise RuntimeError(
                        "staging area requires a new DocumentRecord before publish"
                    )
                self._materialize_source()
            self._store._publish_staging(self)
        except WorkspaceRecoveryError:
            self._closed = True
            self._preserve_for_recovery = True
            raise
        except BaseException as exc:
            self._closed = True
            _cleanup_after_error(self._root, exc)
            raise
        else:
            self._closed = True
            _cleanup_after_success(self._root)

    def discard(self) -> None:
        if self._closed:
            return
        if self._preserve_for_recovery:
            raise RuntimeError("recovery staging cannot be discarded")
        shutil.rmtree(self._root)
        self._closed = True


class WorkspaceStore:
    """Persist the current document set for one workspace."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        write_lock: RLock | None = None,
    ) -> None:
        if isinstance(workspace, str) and not workspace.strip():
            raise ValueError("workspace must be a non-empty path")
        if not isinstance(workspace, (str, Path)):
            raise TypeError("workspace must be a string or Path")
        self.workspace = Path(workspace).expanduser().resolve(strict=False)
        self.write_lock = write_lock or RLock()
        self._manifest_path = self.workspace / "workspace.json"
        self._documents_root = self.workspace / "documents"
        self._indexes_root = self.workspace / "indexes"
        self._staging_root = self.workspace / "staging"

        with self.write_lock:
            self.workspace.mkdir(parents=True, exist_ok=True)
            manifest_exists = self._manifest_path.exists() or _is_link_like(
                self._manifest_path
            )
            managed_layout_existed = any(
                path.exists() or _is_link_like(path)
                for path in (
                    self._documents_root,
                    self._indexes_root,
                    self._staging_root,
                )
            )
            self._initialize_layout()
            if manifest_exists:
                self._load_manifest_unlocked()
                self._validate_recovery_staging()
            elif managed_layout_existed:
                raise ValueError(
                    "workspace manifest is missing while managed documents or "
                    "layout entries exist"
                )
            else:
                _write_json(self._manifest_path, WorkspaceManifest().to_dict())

    @staticmethod
    def _ensure_owned_directory(path: Path) -> None:
        if _is_link_like(path):
            raise ValueError(f"workspace path must not be a symbolic link: {path}")
        if path.exists() and not path.is_dir():
            raise ValueError(f"workspace path must be a directory: {path}")
        path.mkdir(parents=True, exist_ok=True)

    def _initialize_layout(self) -> None:
        self._ensure_owned_directory(self._documents_root)
        self._ensure_owned_directory(self._indexes_root)
        self._ensure_owned_directory(self._staging_root)
        for name in _INDEX_NAMES:
            self._ensure_owned_directory(self._indexes_root / name)

    def _validate_owned_roots(self) -> None:
        for path in (
            self._documents_root,
            self._indexes_root,
            self._staging_root,
            *(self._indexes_root / name for name in _INDEX_NAMES),
        ):
            if _is_link_like(path):
                raise ValueError(f"workspace path is a symbolic link: {path}")
            if not path.is_dir():
                raise ValueError(f"workspace directory does not exist: {path}")

    def _validate_recovery_staging(self) -> None:
        for transaction_root in self._staging_root.iterdir():
            if _is_link_like(transaction_root) or not transaction_root.is_dir():
                raise ValueError(
                    f"workspace recovery staging contains an invalid entry: "
                    f"{transaction_root}"
                )
            for marker in ("backup", "rejected"):
                path = transaction_root / marker
                if path.exists() or _is_link_like(path):
                    raise ValueError(
                        f"workspace recovery staging remains at {transaction_root}"
                    )

    @staticmethod
    def _validate_doc_id(doc_id: str) -> str:
        if not isinstance(doc_id, str) or _DOC_ID_RE.fullmatch(doc_id) is None:
            raise ValueError("doc_id must identify a managed document")
        if doc_id.upper() in _WINDOWS_RESERVED_NAMES:
            raise ValueError("doc_id is reserved by the portable workspace layout")
        return doc_id

    @classmethod
    def _validate_record(cls, record: DocumentRecord) -> None:
        if not isinstance(record, DocumentRecord):
            raise TypeError("record must be a DocumentRecord")
        cls._validate_doc_id(record.doc_id)
        base = f"documents/{record.doc_id}"
        suffix = "pdf" if record.document_type == "pdf" else "md"
        if record.source_relative_path != f"{base}/source.{suffix}":
            raise ValueError(
                "source_relative_path must be the managed source path for its "
                "document type"
            )
        if record.document_relative_path != f"{base}/document.json":
            raise ValueError("document_relative_path must be the managed document path")

    @staticmethod
    def _reject_casefold_collisions(records: tuple[DocumentRecord, ...]) -> None:
        seen: dict[str, str] = {}
        for record in records:
            folded = record.doc_id.casefold()
            previous = seen.get(folded)
            if previous is not None and previous != record.doc_id:
                raise ValueError(
                    f"document ids have a case-insensitive collision: "
                    f"{previous!r} and {record.doc_id!r}"
                )
            seen[folded] = record.doc_id

    def _validate_current_files(self, record: DocumentRecord) -> None:
        document_root = self._documents_root / record.doc_id
        if _is_link_like(document_root):
            raise ValueError(f"document path is a symbolic link: {record.doc_id}")
        if not document_root.is_dir():
            raise ValueError(f"document directory does not exist: {record.doc_id}")
        for relative in (
            record.source_relative_path,
            record.document_relative_path,
        ):
            path = self.workspace / Path(relative)
            if _is_link_like(path):
                raise ValueError(f"document file is a symbolic link: {relative}")
            if not path.is_file():
                raise ValueError(f"document file does not exist: {relative}")

    def _load_manifest_unlocked(self) -> WorkspaceManifest:
        try:
            if _is_link_like(self._manifest_path):
                raise ValueError("workspace.json is a symbolic link")
            if not self._manifest_path.is_file():
                raise ValueError("workspace manifest is missing")
            self._validate_owned_roots()
            value = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            manifest = WorkspaceManifest.from_dict(value)
            if manifest.schema_version != 1:
                raise ValueError("unsupported workspace schema_version")
            self._reject_casefold_collisions(manifest.documents)
            for record in manifest.documents:
                self._validate_record(record)
                self._validate_current_files(record)
                document = self._read_document_unlocked(record)
                self._validate_document_identity(record, document)
            return manifest
        except (
            json.JSONDecodeError,
            OSError,
            UnicodeError,
            TypeError,
            ValueError,
        ) as exc:
            raise ValueError(f"corrupt workspace manifest: {exc}") from exc

    def _read_document_unlocked(self, record: DocumentRecord) -> dict[str, Any]:
        path = self.workspace / Path(record.document_relative_path)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeError) as exc:
            raise ValueError(
                f"corrupt document JSON for {record.doc_id}: {exc}"
            ) from exc
        if not isinstance(value, dict):
            raise ValueError(
                f"corrupt document JSON for {record.doc_id}: expected object"
            )
        return value

    @staticmethod
    def _validate_document_identity(
        record: DocumentRecord,
        document: Mapping[str, Any],
    ) -> None:
        expected = {
            "doc_id": record.doc_id,
            "document_revision": record.document_revision,
            "type": record.document_type,
        }
        for field_name, expected_value in expected.items():
            if field_name in document and document[field_name] != expected_value:
                raise ValueError(
                    f"document {field_name} does not match manifest record"
                )

    @staticmethod
    def _corpus_token(
        manifest: WorkspaceManifest,
        documents: Mapping[str, dict[str, Any]],
    ) -> str:
        payload = {
            "schema_version": manifest.schema_version,
            "documents": [
                {
                    "record": record.to_dict(),
                    "document": documents[record.doc_id],
                }
                for record in sorted(manifest.documents, key=lambda item: item.doc_id)
            ],
        }
        encoded = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return "sha256:" + hashlib.sha256(encoded).hexdigest()

    def _snapshot_unlocked(
        self,
        manifest: WorkspaceManifest | None = None,
    ) -> WorkspaceSnapshot:
        current = manifest or self._load_manifest_unlocked()
        documents = {
            record.doc_id: self._read_document_unlocked(record)
            for record in current.documents
        }
        token = self._corpus_token(current, documents)
        items = tuple(
            (record.doc_id, documents[record.doc_id]) for record in current.documents
        )
        return WorkspaceSnapshot(current, token, items)

    def snapshot(self) -> WorkspaceSnapshot:
        """Read a consistent manifest/document snapshot under the store lock."""
        with self.write_lock:
            return self._snapshot_unlocked()

    load_snapshot = snapshot

    def _snapshot_for_stage_unlocked(
        self,
        snapshot_token: str | None,
    ) -> WorkspaceSnapshot:
        if snapshot_token is not None and (
            not isinstance(snapshot_token, str) or not snapshot_token.strip()
        ):
            raise ValueError("snapshot_token must be a non-empty string")
        snapshot = self._snapshot_unlocked()
        if snapshot_token is not None and snapshot.corpus_token != snapshot_token:
            raise RuntimeError("workspace corpus changed before staging")
        return snapshot

    def _record_unlocked(
        self, doc_id: str, manifest: WorkspaceManifest | None = None
    ) -> DocumentRecord:
        normalized = self._validate_doc_id(doc_id)
        current = manifest or self._load_manifest_unlocked()
        for record in current.documents:
            if record.doc_id == normalized:
                return record
        raise KeyError(f"unknown document: {normalized}")

    def _new_staging(
        self,
        *,
        expected_doc_id: str | None = None,
        expected_document_type: Literal["pdf", "md"] | None = None,
        expected_revision: str | None = None,
        expected_corpus_token: str,
        record: DocumentRecord | None = None,
        delete: bool = False,
    ) -> StagingArea:
        root = self._staging_root / uuid4().hex
        root.mkdir(parents=False)
        try:
            return StagingArea(
                self,
                root,
                expected_doc_id=expected_doc_id,
                expected_document_type=expected_document_type,
                expected_revision=expected_revision,
                expected_corpus_token=expected_corpus_token,
                record=record,
                delete=delete,
            )
        except BaseException as exc:
            _cleanup_after_error(root, exc)
            raise

    def _validate_binding(
        self,
        record: DocumentRecord,
        *,
        expected_doc_id: str | None,
        expected_document_type: Literal["pdf", "md"] | None,
        expected_revision: str | None,
    ) -> str | None:
        with self.write_lock:
            self._validate_record(record)
            if expected_doc_id is not None and record.doc_id != expected_doc_id:
                raise ValueError("DocumentRecord doc_id does not match staging")
            manifest = self._load_manifest_unlocked()
            current = next(
                (
                    item
                    for item in manifest.documents
                    if item.doc_id.casefold() == record.doc_id.casefold()
                ),
                None,
            )
            if current is not None and current.doc_id != record.doc_id:
                raise ValueError("document id has a case-insensitive collision")
            if expected_revision is not None and (
                current is None or current.document_revision != expected_revision
            ):
                raise RuntimeError("workspace document changed while staging")
            current_type = (
                current.document_type if current is not None else expected_document_type
            )
            if current_type is not None and record.document_type != current_type:
                raise ValueError("DocumentRecord type does not match staging")
            return current.document_revision if current is not None else None

    def list_documents(self) -> list[DocumentRecord]:
        with self.write_lock:
            return list(self._load_manifest_unlocked().documents)

    def get_document_record(self, doc_id: str) -> DocumentRecord:
        with self.write_lock:
            return self._record_unlocked(doc_id)

    def load_document(self, doc_id: str) -> dict[str, Any]:
        with self.write_lock:
            record = self._record_unlocked(doc_id)
            return self._read_document_unlocked(record)

    def load_source(self, doc_id: str) -> bytes:
        with self.write_lock:
            record = self._record_unlocked(doc_id)
            return (self.workspace / Path(record.source_relative_path)).read_bytes()

    def stage(
        self,
        document: str | DocumentRecord | None = None,
        *,
        snapshot_token: str | None = None,
    ) -> StagingArea:
        with self.write_lock:
            snapshot = self._snapshot_for_stage_unlocked(snapshot_token)
            if isinstance(document, DocumentRecord):
                self._validate_record(document)
                try:
                    current = self._record_unlocked(
                        document.doc_id,
                        snapshot.manifest,
                    )
                except KeyError:
                    current = None
                if (
                    current is not None
                    and current.document_type != document.document_type
                ):
                    raise ValueError(
                        "DocumentRecord type does not match current document"
                    )
                return self._new_staging(
                    expected_doc_id=document.doc_id,
                    expected_document_type=(
                        current.document_type if current is not None else None
                    ),
                    expected_revision=(
                        current.document_revision if current is not None else None
                    ),
                    expected_corpus_token=snapshot.corpus_token,
                    record=document,
                )
            if document is None:
                return self._new_staging(
                    expected_corpus_token=snapshot.corpus_token,
                )
            current = self._record_unlocked(document, snapshot.manifest)
            return self._new_staging(
                expected_doc_id=current.doc_id,
                expected_document_type=current.document_type,
                expected_revision=current.document_revision,
                expected_corpus_token=snapshot.corpus_token,
            )

    def stage_delete(
        self,
        doc_id: str,
        *,
        snapshot_token: str | None = None,
    ) -> StagingArea:
        with self.write_lock:
            snapshot = self._snapshot_for_stage_unlocked(snapshot_token)
            current = self._record_unlocked(doc_id, snapshot.manifest)
            return self._new_staging(
                expected_doc_id=current.doc_id,
                expected_document_type=current.document_type,
                expected_revision=current.document_revision,
                expected_corpus_token=snapshot.corpus_token,
                delete=True,
            )

    def publish_document(
        self,
        record: DocumentRecord,
        source: bytes,
        document: dict[str, Any],
    ) -> None:
        staging = self.stage(record)
        try:
            staging.write_source(source)
            staging.write_document(document)
            staging.publish()
        except BaseException as exc:
            try:
                staging.discard()
            except BaseException as cleanup_error:
                exc.add_note(
                    "workspace staging discard also failed: "
                    f"{type(cleanup_error).__name__}: {cleanup_error}"
                )
            raise

    def delete_document(self, doc_id: str) -> None:
        self.stage_delete(doc_id).publish()

    def _next_manifest(
        self,
        staging: StagingArea,
        manifest: WorkspaceManifest,
    ) -> WorkspaceManifest:
        matching = next(
            (
                (index, record)
                for index, record in enumerate(manifest.documents)
                if record.doc_id.casefold()
                == (staging._expected_doc_id or "").casefold()
            ),
            None,
        )
        if matching is not None and matching[1].doc_id != staging._expected_doc_id:
            raise ValueError("document id has a case-insensitive collision")
        if staging._expected_revision is not None:
            if (
                matching is None
                or matching[1].document_revision != staging._expected_revision
            ):
                raise RuntimeError("workspace document changed while staging")
        elif matching is not None:
            raise RuntimeError("workspace document changed while staging")

        if staging._delete:
            if matching is None:
                raise RuntimeError("workspace document changed while staging")
            records = tuple(
                record
                for record in manifest.documents
                if record.doc_id != staging._expected_doc_id
            )
        else:
            record = staging._record
            if record is None:
                raise RuntimeError("staging area is not bound to a DocumentRecord")
            records_list = list(manifest.documents)
            if matching is not None:
                records_list[matching[0]] = record
            else:
                target = self._documents_root / record.doc_id
                if target.exists() or _is_link_like(target):
                    raise ValueError(
                        "managed document directory exists without a manifest record"
                    )
                records_list.append(record)
            records = tuple(records_list)
        self._reject_casefold_collisions(records)
        return WorkspaceManifest(
            schema_version=manifest.schema_version,
            documents=records,
        )

    def _validate_active_index_snapshots(self, staging: StagingArea) -> None:
        for name in _INDEX_NAMES:
            live_root = self._indexes_root / name
            if not live_root.is_dir():
                continue
            if any(live_root.iterdir()) and not staging.has_prepared_index(name):
                raise RuntimeError(
                    f"active index {name!r} requires a prepared snapshot"
                )

    def _publish_staging(self, staging: StagingArea) -> None:
        doc_id = staging._expected_doc_id or (
            staging._record.doc_id if staging._record is not None else None
        )
        if doc_id is None:
            raise RuntimeError("staging area is not bound to a document")
        with self.write_lock:
            current_snapshot = self._snapshot_unlocked()
            if current_snapshot.corpus_token != staging.snapshot_token:
                raise RuntimeError("workspace corpus changed while staging")
            self._validate_active_index_snapshots(staging)
            manifest = current_snapshot.manifest
            next_manifest = self._next_manifest(staging, manifest)
            staged_manifest = staging._prepared_root / "workspace.json"
            _write_json(staged_manifest, next_manifest.to_dict())

            operations: list[_CommitOperation] = [
                _CommitOperation(
                    label="document",
                    target=self._documents_root / doc_id,
                    prepared=None if staging._delete else staging._document_root,
                    backup=staging._root / "backup" / "document",
                )
            ]
            for name in _INDEX_NAMES:
                prepared = staging._prepared_indexes.get(name)
                if prepared is not None:
                    operations.append(
                        _CommitOperation(
                            label=f"index-{name}",
                            target=self._indexes_root / name,
                            prepared=prepared,
                            backup=staging._root / "backup" / f"index-{name}",
                        )
                    )
            operations.append(
                _CommitOperation(
                    label="manifest",
                    target=self._manifest_path,
                    prepared=staged_manifest,
                    backup=staging._root / "backup" / "workspace.json",
                )
            )
            self._commit_operations(
                operations,
                operation="delete" if staging._delete else "publish",
                doc_id=doc_id,
                transaction_root=staging._root,
            )

    @staticmethod
    def _rollback_operations(
        applied: list[_CommitOperation],
        transaction_root: Path,
    ) -> list[BaseException]:
        errors: list[BaseException] = []
        rejected_root = transaction_root / "rejected"
        for item in reversed(applied):
            if item.old_move_intended and (
                item.backup.exists() or _is_link_like(item.backup)
            ):
                item.old_moved = True
            if item.new_publish_intended and item.prepared is not None:
                prepared_remains = item.prepared.exists() or _is_link_like(
                    item.prepared
                )
                target_exists = item.target.exists() or _is_link_like(item.target)
                if target_exists and not prepared_remains:
                    item.new_published = True
            target_available = not (item.target.exists() or _is_link_like(item.target))
            if item.new_published and not target_available:
                rejected = rejected_root / item.label
                try:
                    rejected.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(item.target, rejected)
                    target_available = True
                except BaseException as exc:
                    errors.append(exc)
                    target_available = False
            if item.old_moved and item.backup.exists():
                if not target_available:
                    errors.append(
                        RuntimeError(
                            f"cannot restore {item.label}; published target remains"
                        )
                    )
                    continue
                try:
                    item.target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(item.backup, item.target)
                except BaseException as exc:
                    errors.append(exc)
        return errors

    @staticmethod
    def _validate_prepared_operations(
        operations: list[_CommitOperation],
        transaction_root: Path,
    ) -> None:
        resolved_root = transaction_root.resolve(strict=True)
        for item in operations:
            prepared = item.prepared
            if prepared is None:
                continue
            if _is_link_like(prepared):
                raise ValueError(f"prepared {item.label} must not be a symbolic link")
            try:
                prepared.resolve(strict=True).relative_to(resolved_root)
            except (FileNotFoundError, ValueError) as exc:
                raise ValueError(
                    f"prepared {item.label} must remain inside staging"
                ) from exc
            if item.label == "manifest":
                if not prepared.is_file():
                    raise ValueError("prepared manifest must be a file")
                continue
            if not prepared.is_dir():
                raise ValueError(f"prepared {item.label} must be a directory")
            for current_root, directories, filenames in os.walk(
                prepared,
                followlinks=False,
            ):
                current = Path(current_root)
                for name in (*directories, *filenames):
                    child = current / name
                    if _is_link_like(child):
                        raise ValueError(
                            f"prepared {item.label} contains a symbolic link"
                        )

    def _commit_operations(
        self,
        operations: list[_CommitOperation],
        *,
        operation: str,
        doc_id: str,
        transaction_root: Path,
    ) -> None:
        applied: list[_CommitOperation] = []
        try:
            self._validate_prepared_operations(operations, transaction_root)
            for item in operations:
                item.backup.parent.mkdir(parents=True, exist_ok=True)
                applied.append(item)
                if item.target.exists() or _is_link_like(item.target):
                    item.old_move_intended = True
                    os.replace(item.target, item.backup)
                    item.old_moved = True
                if item.prepared is not None:
                    item.target.parent.mkdir(parents=True, exist_ok=True)
                    item.new_publish_intended = True
                    os.replace(item.prepared, item.target)
                    item.new_published = True
            self._load_manifest_unlocked()
        except BaseException as publish_error:
            rollback_errors = self._rollback_operations(applied, transaction_root)
            if rollback_errors:
                raise WorkspaceRecoveryError(
                    operation=operation,
                    doc_id=doc_id,
                    transaction_root=transaction_root,
                    publish_error=publish_error,
                    rollback_errors=tuple(rollback_errors),
                ) from publish_error
            raise


__all__ = [
    "StagingArea",
    "WorkspaceRecoveryError",
    "WorkspaceSnapshot",
    "WorkspaceStore",
]

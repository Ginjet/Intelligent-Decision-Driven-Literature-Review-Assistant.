"""Typed values exchanged by document, workspace, and evidence services."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import ntpath
import re
from typing import Any, Generic, Literal, TypeVar

from ._values import freeze_json_object, thaw_json
from .errors import PageIndexError


_MANAGED_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _clean_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _optional_clean_string(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _clean_string(value, field_name)


def _managed_doc_id(value: object) -> str:
    doc_id = _clean_string(value, "doc_id")
    if _MANAGED_DOC_ID_RE.fullmatch(doc_id) is None:
        raise ValueError(
            "doc_id must match ^[A-Za-z0-9][A-Za-z0-9_-]*$"
        )
    return doc_id


def _relative_posix_path(value: object, field_name: str) -> str:
    raw = _clean_string(value, field_name)
    drive, _ = ntpath.splitdrive(raw)
    normalized = raw.replace("\\", "/")
    segments = normalized.split("/")
    if (
        drive
        or normalized.startswith("/")
        or any(segment in {".", ".."} for segment in segments)
    ):
        raise ValueError(f"{field_name} must be a relative POSIX path")
    normalized_segments = [segment for segment in segments if segment]
    if not normalized_segments:
        raise ValueError(f"{field_name} must be a relative POSIX path")
    return "/".join(normalized_segments)


def _optional_relative_posix_path(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _relative_posix_path(value, field_name)


@dataclass(frozen=True, slots=True)
class UploadedDocument:
    filename: str
    content: bytes

    def __post_init__(self) -> None:
        object.__setattr__(self, "filename", _clean_string(self.filename, "filename"))
        if not isinstance(self.content, (bytes, bytearray, memoryview)):
            raise ValueError("content must be bytes")
        content = bytes(self.content)
        if not content:
            raise ValueError("content must not be empty")
        object.__setattr__(self, "content", content)


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    document_type: Literal["pdf", "md"]
    doc_name: str
    document: Mapping[str, Any]
    sidecar: Mapping[str, Any]
    document_revision: str

    def __post_init__(self) -> None:
        if self.document_type not in {"pdf", "md"}:
            raise ValueError("document_type must be pdf or md")
        object.__setattr__(self, "doc_name", _clean_string(self.doc_name, "doc_name"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        document = freeze_json_object(self.document, "document")
        sidecar = freeze_json_object(self.sidecar, "sidecar")
        sidecar_revision = sidecar.get("document_revision")
        if sidecar_revision is not None and sidecar_revision != self.document_revision:
            raise ValueError("sidecar document_revision must match parsed document")
        object.__setattr__(self, "document", document)
        object.__setattr__(self, "sidecar", sidecar)

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_type": self.document_type,
            "doc_name": self.doc_name,
            "document": thaw_json(self.document, "document"),
            "sidecar": thaw_json(self.sidecar, "sidecar"),
            "document_revision": self.document_revision,
        }


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    doc_id: str
    document_revision: str
    document_type: Literal["pdf", "md"]
    doc_name: str
    source_relative_path: str
    document_relative_path: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _managed_doc_id(self.doc_id))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        if self.document_type not in {"pdf", "md"}:
            raise ValueError("document_type must be pdf or md")
        object.__setattr__(self, "doc_name", _clean_string(self.doc_name, "doc_name"))
        object.__setattr__(
            self,
            "source_relative_path",
            _relative_posix_path(self.source_relative_path, "source_relative_path"),
        )
        object.__setattr__(
            self,
            "document_relative_path",
            _relative_posix_path(
                self.document_relative_path, "document_relative_path"
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "doc_id": self.doc_id,
            "document_revision": self.document_revision,
            "document_type": self.document_type,
            "doc_name": self.doc_name,
            "source_relative_path": self.source_relative_path,
            "document_relative_path": self.document_relative_path,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "DocumentRecord":
        if not isinstance(value, Mapping):
            raise ValueError("DocumentRecord must be an object")
        expected = {
            "doc_id",
            "document_revision",
            "document_type",
            "doc_name",
            "source_relative_path",
            "document_relative_path",
        }
        if set(value) != expected:
            raise ValueError("DocumentRecord fields do not match the manifest schema")
        return cls(**{name: value[name] for name in expected})


@dataclass(frozen=True, slots=True)
class DocumentDelta:
    action: Literal["add", "update", "delete"]
    doc_id: str
    previous_revision: str | None = None
    document_revision: str | None = None
    previous_sidecar: Mapping[str, Any] | None = field(default=None, repr=False)
    sidecar: Mapping[str, Any] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _managed_doc_id(self.doc_id))
        object.__setattr__(
            self,
            "previous_revision",
            _optional_clean_string(self.previous_revision, "previous_revision"),
        )
        object.__setattr__(
            self,
            "document_revision",
            _optional_clean_string(self.document_revision, "document_revision"),
        )
        previous_sidecar = (
            None
            if self.previous_sidecar is None
            else freeze_json_object(self.previous_sidecar, "previous_sidecar")
        )
        sidecar = (
            None
            if self.sidecar is None
            else freeze_json_object(self.sidecar, "sidecar")
        )
        object.__setattr__(self, "previous_sidecar", previous_sidecar)
        object.__setattr__(self, "sidecar", sidecar)

        if self.action == "add":
            if (
                self.previous_revision is not None
                or previous_sidecar is not None
                or self.document_revision is None
                or sidecar is None
            ):
                raise ValueError("add delta must contain only the new sidecar")
        elif self.action == "update":
            if (
                self.previous_revision is None
                or self.document_revision is None
                or previous_sidecar is None
                or sidecar is None
            ):
                raise ValueError("update delta requires old and new sidecars")
        elif self.action == "delete":
            if (
                self.previous_revision is None
                or self.document_revision is not None
                or previous_sidecar is None
                or sidecar is not None
            ):
                raise ValueError("delete delta must contain only the old sidecar")
        else:
            raise ValueError("unsupported document delta action")

        if previous_sidecar is not None and (
            previous_sidecar.get("doc_id") != self.doc_id
            or previous_sidecar.get("document_revision") != self.previous_revision
        ):
            raise ValueError("previous sidecar does not match the delta identity")
        if sidecar is not None and (
            sidecar.get("doc_id") != self.doc_id
            or sidecar.get("document_revision") != self.document_revision
        ):
            raise ValueError("new sidecar does not match the delta identity")

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "doc_id": self.doc_id,
            "previous_revision": self.previous_revision,
            "document_revision": self.document_revision,
            "previous_sidecar": (
                None
                if self.previous_sidecar is None
                else thaw_json(self.previous_sidecar, "previous_sidecar")
            ),
            "sidecar": (
                None
                if self.sidecar is None
                else thaw_json(self.sidecar, "sidecar")
            ),
        }


@dataclass(frozen=True, slots=True)
class PreparedIndexes:
    bm25_relative_path: str | None = None
    embedding_cache_relative_path: str | None = None
    faiss_relative_path: str | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "bm25_relative_path",
            _optional_relative_posix_path(
                self.bm25_relative_path, "bm25_relative_path"
            ),
        )
        object.__setattr__(
            self,
            "embedding_cache_relative_path",
            _optional_relative_posix_path(
                self.embedding_cache_relative_path,
                "embedding_cache_relative_path",
            ),
        )
        object.__setattr__(
            self,
            "faiss_relative_path",
            _optional_relative_posix_path(
                self.faiss_relative_path, "faiss_relative_path"
            ),
        )
        object.__setattr__(
            self,
            "diagnostics",
            freeze_json_object(self.diagnostics, "diagnostics"),
        )

    @classmethod
    def empty(cls) -> "PreparedIndexes":
        return cls()

    def to_dict(self) -> dict[str, Any]:
        return {
            "bm25_relative_path": self.bm25_relative_path,
            "embedding_cache_relative_path": self.embedding_cache_relative_path,
            "faiss_relative_path": self.faiss_relative_path,
            "diagnostics": thaw_json(self.diagnostics, "diagnostics"),
        }


@dataclass(frozen=True, slots=True)
class WorkspaceManifest:
    schema_version: int = 1
    documents: tuple[DocumentRecord, ...] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version < 1
        ):
            raise ValueError("schema_version must be a positive integer")
        if isinstance(self.documents, (str, bytes)) or not isinstance(
            self.documents, Sequence
        ):
            raise ValueError("documents must be a sequence of DocumentRecord values")
        documents = tuple(self.documents)
        if any(not isinstance(record, DocumentRecord) for record in documents):
            raise ValueError("documents must contain only DocumentRecord values")
        doc_ids = [record.doc_id for record in documents]
        if len(doc_ids) != len(set(doc_ids)):
            raise ValueError("documents must not contain duplicate doc_id values")
        object.__setattr__(self, "documents", documents)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "documents": [record.to_dict() for record in self.documents],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> "WorkspaceManifest":
        if not isinstance(value, Mapping):
            raise ValueError("WorkspaceManifest must be an object")
        if set(value) != {"schema_version", "documents"}:
            raise ValueError("WorkspaceManifest fields do not match the manifest schema")
        documents = value["documents"]
        if isinstance(documents, (str, bytes)) or not isinstance(documents, Sequence):
            raise ValueError("documents must be an array")
        return cls(
            schema_version=value["schema_version"],
            documents=tuple(DocumentRecord.from_dict(item) for item in documents),
        )


BatchValue = TypeVar("BatchValue")


@dataclass(frozen=True, slots=True)
class BatchResult(Generic[BatchValue]):
    input_index: int
    value: BatchValue | None = None
    error: PageIndexError | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.input_index, bool)
            or not isinstance(self.input_index, int)
            or self.input_index < 0
        ):
            raise ValueError("input_index must be a non-negative integer")
        if (self.value is None) == (self.error is None):
            raise ValueError("BatchResult requires exactly one of value or error")
        if self.error is not None:
            if not isinstance(self.error, PageIndexError):
                raise ValueError("error must be a PageIndexError")
            details = dict(self.error.details or {})
            existing_index = details.get("input_index", self.input_index)
            if existing_index != self.input_index:
                raise ValueError("error input_index does not match BatchResult")
            details["input_index"] = self.input_index
            object.__setattr__(
                self,
                "error",
                PageIndexError(self.error.code, self.error.message, details),
            )
        elif isinstance(self.value, Mapping):
            object.__setattr__(
                self,
                "value",
                freeze_json_object(self.value, "value"),
            )

    @classmethod
    def success(cls, input_index: int, value: BatchValue) -> "BatchResult[BatchValue]":
        return cls(input_index=input_index, value=value)

    @classmethod
    def failure(
        cls, input_index: int, error: PageIndexError
    ) -> "BatchResult[BatchValue]":
        return cls(input_index=input_index, error=error)

    def to_dict(self) -> dict[str, Any]:
        if self.error is not None:
            return {"input_index": self.input_index, "error": self.error.to_dict()}
        value = self.value
        to_dict = getattr(value, "to_dict", None)
        serialized = to_dict() if callable(to_dict) else thaw_json(value, "value")
        return {"input_index": self.input_index, "value": serialized}


__all__ = [
    "BatchResult",
    "DocumentDelta",
    "DocumentRecord",
    "ParsedDocument",
    "PreparedIndexes",
    "UploadedDocument",
    "WorkspaceManifest",
]

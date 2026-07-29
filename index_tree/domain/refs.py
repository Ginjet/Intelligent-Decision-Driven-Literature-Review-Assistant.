"""Immutable identities and evidence locators used by the backend."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from typing import TypeAlias, TypeVar


def _clean_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _positive_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


ReferenceType = TypeVar("ReferenceType", bound="_Reference")


class _Reference:
    __slots__ = ()

    @classmethod
    def from_dict(
        cls: type[ReferenceType], value: Mapping[str, object]
    ) -> ReferenceType:
        if not isinstance(value, Mapping):
            raise ValueError(f"{cls.__name__} must be an object")
        expected = {item.name for item in fields(cls)}
        supplied = set(value)
        missing = sorted(expected - supplied)
        unknown = sorted(supplied - expected, key=repr)
        if missing:
            raise ValueError(f"{cls.__name__} missing fields: {missing}")
        if unknown:
            raise ValueError(f"{cls.__name__} unknown fields: {unknown}")
        return cls(**{name: value[name] for name in expected})

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DocumentRef(_Reference):
    doc_id: str
    document_revision: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )


@dataclass(frozen=True, slots=True)
class NodeRef(_Reference):
    doc_id: str
    node_id: str
    document_revision: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(self, "node_id", _clean_string(self.node_id, "node_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )


@dataclass(frozen=True, slots=True)
class PageRef(_Reference):
    doc_id: str
    document_revision: str
    physical_page: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        object.__setattr__(
            self,
            "physical_page",
            _positive_int(self.physical_page, "physical_page"),
        )


@dataclass(frozen=True, slots=True)
class LineRangeRef(_Reference):
    doc_id: str
    document_revision: str
    start_line: int
    end_line: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        start_line = _positive_int(self.start_line, "start_line")
        end_line = _positive_int(self.end_line, "end_line")
        if end_line < start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        object.__setattr__(self, "start_line", start_line)
        object.__setattr__(self, "end_line", end_line)


@dataclass(frozen=True, slots=True)
class ExtractedAssetRef(_Reference):
    doc_id: str
    document_revision: str
    asset_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        object.__setattr__(self, "asset_id", _clean_string(self.asset_id, "asset_id"))


@dataclass(frozen=True, slots=True)
class RenderedPageRef(_Reference):
    doc_id: str
    document_revision: str
    physical_page: int
    render_profile: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "doc_id", _clean_string(self.doc_id, "doc_id"))
        object.__setattr__(
            self,
            "document_revision",
            _clean_string(self.document_revision, "document_revision"),
        )
        object.__setattr__(
            self,
            "physical_page",
            _positive_int(self.physical_page, "physical_page"),
        )
        object.__setattr__(
            self,
            "render_profile",
            _clean_string(self.render_profile, "render_profile"),
        )


EvidenceRef: TypeAlias = PageRef | LineRangeRef | ExtractedAssetRef


__all__ = [
    "DocumentRef",
    "EvidenceRef",
    "ExtractedAssetRef",
    "LineRangeRef",
    "NodeRef",
    "PageRef",
    "RenderedPageRef",
]

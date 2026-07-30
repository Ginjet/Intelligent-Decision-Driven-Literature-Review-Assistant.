"""Strict Pydantic request and response schemas for the HTTP API boundary."""

from __future__ import annotations

import math
import re
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic.experimental.missing_sentinel import MISSING

from index_tree.domain.candidates import SearchRequest
from index_tree.domain.refs import (
    DocumentRef,
    ExtractedAssetRef,
    LineRangeRef,
    NodeRef,
    PageRef,
)

_PRIVATE_METADATA_KEY_RE = re.compile(
    r"(?:^|_)(?:absolute_?)?(?:path|source|output|uri|url)(?:$|_)|"
    r"secret|credential|password|token|api[_-]?key",
    re.IGNORECASE,
)
_PRIVATE_METADATA_VALUE_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|(?:^|\s)/[^\s]*|\\\\|file://|"
    r"sk-(?:proj-)?[A-Za-z0-9_-]+|bearer\s+\S+|eyJ[A-Za-z0-9_-]+\.)",
    re.IGNORECASE,
)


def _reject_private_string(value: str) -> str:
    if _PRIVATE_METADATA_VALUE_RE.search(value):
        raise ValueError("value contains private data")
    return value


NonEmptyString = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, strict=True),
]
PositiveInteger = Annotated[int, Field(strict=True, gt=0)]
NonNegativeInteger = Annotated[int, Field(strict=True, ge=0)]
StrictString = Annotated[str, StringConstraints(strict=True)]
FiniteFloat = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Cursor = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9]+$", strict=True),
]
ManagedDocId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
        strict=True,
    ),
    AfterValidator(_reject_private_string),
]
RevisionHash = Annotated[
    str,
    StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$", strict=True),
]
SafeNodeId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=256,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
        strict=True,
    ),
    AfterValidator(_reject_private_string),
]
StableAssetId = Annotated[
    str,
    StringConstraints(pattern=r"^asset-[0-9a-f]{64}$", strict=True),
]
PublicIdentifier = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
        strict=True,
    ),
    AfterValidator(_reject_private_string),
]
Base64Value = Annotated[
    str,
    StringConstraints(
        min_length=1,
        pattern=r"^[A-Za-z0-9+/]*={0,2}$",
        strict=True,
    ),
]
PublicText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=65536, strict=True),
]
SafeDiagnosticText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=2000, strict=True),
    AfterValidator(_reject_private_string),
]
PublicScalar = SafeDiagnosticText | StrictBool | StrictInt | FiniteFloat
MediaType = Annotated[
    str,
    StringConstraints(
        min_length=3,
        max_length=127,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$",
        strict=True,
    ),
]
BboxCoordinate = StrictInt | FiniteFloat
BoundingBox = Annotated[list[BboxCoordinate], Field(min_length=4, max_length=4)]


def _validate_public_json(value: JsonValue, *, reject_private: bool) -> JsonValue:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("response JSON must contain only finite numbers")
    if isinstance(value, str):
        if reject_private and _PRIVATE_METADATA_VALUE_RE.search(value):
            raise ValueError("response metadata contains a private value")
        return value
    if isinstance(value, list):
        return [
            _validate_public_json(item, reject_private=reject_private) for item in value
        ]
    if isinstance(value, dict):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if reject_private and _PRIVATE_METADATA_KEY_RE.search(key):
                raise ValueError("response metadata contains a private key")
            result[key] = _validate_public_json(item, reject_private=reject_private)
        return result
    return value


def _strip_string(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


SearchLevel = Annotated[
    Literal["document", "section", "node"],
    BeforeValidator(_strip_string),
]
SearchMode = Annotated[
    Literal["auto", "bm25", "semantic", "fusion"],
    BeforeValidator(_strip_string),
]
ParsedPageInclude = Annotated[
    Literal["text", "blocks", "assets"],
    BeforeValidator(_strip_string),
]

StringValue = TypeVar("StringValue", bound=str)


def _reject_duplicates(values: list[StringValue], field_name: str) -> list[StringValue]:
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must not contain duplicates")
    return values


class _StrictRequestModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
    )


class _StrictResponseModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        validate_default=True,
    )


class DocumentRefSchema(_StrictRequestModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash

    def to_domain(self) -> DocumentRef:
        return DocumentRef(
            doc_id=self.doc_id,
            document_revision=self.document_revision,
        )


class NodeRefSchema(_StrictRequestModel):
    doc_id: ManagedDocId
    node_id: SafeNodeId
    document_revision: RevisionHash

    def to_domain(self) -> NodeRef:
        return NodeRef(
            doc_id=self.doc_id,
            node_id=self.node_id,
            document_revision=self.document_revision,
        )


class PageRefSchema(_StrictRequestModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    physical_page: PositiveInteger

    def to_domain(self) -> PageRef:
        return PageRef(
            doc_id=self.doc_id,
            document_revision=self.document_revision,
            physical_page=self.physical_page,
        )


class LineRangeRefSchema(_StrictRequestModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    start_line: PositiveInteger
    end_line: PositiveInteger

    @model_validator(mode="after")
    def validate_line_order(self) -> LineRangeRefSchema:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self

    def to_domain(self) -> LineRangeRef:
        return LineRangeRef(
            doc_id=self.doc_id,
            document_revision=self.document_revision,
            start_line=self.start_line,
            end_line=self.end_line,
        )


class ExtractedAssetRefSchema(_StrictRequestModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    asset_id: StableAssetId

    def to_domain(self) -> ExtractedAssetRef:
        return ExtractedAssetRef(
            doc_id=self.doc_id,
            document_revision=self.document_revision,
            asset_id=self.asset_id,
        )


class SearchRequestSchema(_StrictRequestModel):
    query: NonEmptyString
    levels: Annotated[list[SearchLevel], Field(min_length=1)] = Field(
        default_factory=lambda: ["document", "section", "node"]
    )
    doc_ids: list[ManagedDocId] | None = None
    mode: SearchMode = "auto"
    bm25_union_top_k: NonNegativeInteger = 0
    allow_degraded: StrictBool = False

    @field_validator("levels")
    @classmethod
    def validate_levels(cls, values: list[SearchLevel]) -> list[SearchLevel]:
        return _reject_duplicates(values, "levels")

    @field_validator("doc_ids")
    @classmethod
    def validate_doc_ids(
        cls,
        values: list[str] | None,
    ) -> list[str] | None:
        if values is None:
            return None
        return _reject_duplicates(values, "doc_ids")

    def to_domain(self) -> SearchRequest:
        return SearchRequest(
            query=self.query,
            levels=tuple(self.levels),
            doc_ids=None if self.doc_ids is None else tuple(self.doc_ids),
            mode=self.mode,
            bm25_union_top_k=self.bm25_union_top_k,
            allow_degraded=self.allow_degraded,
        )


class DocumentDescriptorsRequest(_StrictRequestModel):
    document_refs: list[DocumentRefSchema]


class NodeDescriptorsRequest(_StrictRequestModel):
    node_refs: list[NodeRefSchema]


class RootNodesRequest(_StrictRequestModel):
    document_ref: DocumentRefSchema
    cursor: NonEmptyString | None = None
    limit: PositiveInteger | None = None


class NodeGuideRequest(_StrictRequestModel):
    node_ref: NodeRefSchema
    cursor: StrictString | None = None
    limit: StrictInt | None = None


class DocumentTreeRequest(_StrictRequestModel):
    document_ref: DocumentRefSchema
    token_budget: PositiveInteger


class NodeEvidenceRefsRequest(_StrictRequestModel):
    node_refs: list[NodeRefSchema]


class LineRangesRequest(_StrictRequestModel):
    line_range_refs: list[LineRangeRefSchema]


class ParsedPagesRequest(_StrictRequestModel):
    page_refs: list[PageRefSchema]
    include: Annotated[list[ParsedPageInclude], Field(min_length=1)] | None = None

    @field_validator("include")
    @classmethod
    def validate_include(
        cls,
        values: list[ParsedPageInclude] | None,
    ) -> list[ParsedPageInclude] | None:
        if values is None:
            return None
        return _reject_duplicates(values, "include")


class ExtractedAssetsRequest(_StrictRequestModel):
    asset_refs: list[ExtractedAssetRefSchema]


class RenderedPagesRequest(_StrictRequestModel):
    page_refs: list[PageRefSchema]


class ErrorBodySchema(_StrictResponseModel):
    code: PublicIdentifier
    message: NonEmptyString
    details: dict[str, JsonValue] = Field(default_factory=dict)


class ErrorResponseSchema(_StrictResponseModel):
    error: ErrorBodySchema


class DocumentMutationResponseSchema(_StrictResponseModel):
    action: Literal["add", "update", "delete"]
    doc_id: ManagedDocId
    document_revision: RevisionHash
    document_type: Literal["pdf", "md"]
    doc_name: PublicText
    changed: StrictBool
    previous_revision: RevisionHash | None


class DocumentDescriptorSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    document_type: Literal["pdf", "md"]
    doc_name: PublicText
    doc_description: PublicText | Literal[""] = ""
    page_count: NonNegativeInteger | None = None
    line_count: NonNegativeInteger | None = None

    @model_validator(mode="after")
    def validate_document_extent(self) -> DocumentDescriptorSchema:
        supplied = self.model_fields_set
        if self.document_type == "pdf":
            if "page_count" not in supplied or self.page_count is None:
                raise ValueError("PDF descriptors require page_count")
            if "line_count" in supplied:
                raise ValueError("PDF descriptors must not contain line_count")
        else:
            if "line_count" not in supplied or self.line_count is None:
                raise ValueError("Markdown descriptors require line_count")
            if "page_count" in supplied:
                raise ValueError("Markdown descriptors must not contain page_count")
        return self


class DocumentListResponseSchema(_StrictResponseModel):
    documents: list[DocumentDescriptorSchema]
    next_cursor: Cursor | None = None


class AgentDocumentListResponseSchema(_StrictResponseModel):
    documents: list[DocumentRefSchema]
    next_cursor: Cursor | None = None


class CandidateHitSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    node_id: SafeNodeId | None = None
    match_level: Literal["document", "section", "node"]
    rank: PositiveInteger
    retrieval_rank: PositiveInteger | None = None
    reranker_score: FiniteFloat | None = None

    @model_validator(mode="after")
    def validate_candidate_identity(self) -> CandidateHitSchema:
        if (self.node_id is None) != (self.match_level == "document"):
            raise ValueError(
                "document hits must omit node_id and node hits require node_id"
            )
        return self


class Bm25UnionDiagnosticsSchema(_StrictResponseModel):
    requested_top_k: NonNegativeInteger
    used: StrictBool
    semantic_pool_count: NonNegativeInteger | None = None
    bm25_prefix_count: NonNegativeInteger | None = None
    overlap_count: NonNegativeInteger | None = None
    bm25_only_count: NonNegativeInteger | None = None
    union_count: NonNegativeInteger | None = None
    semantic_pool_preserved: StrictBool
    fallback_reason: SafeDiagnosticText | None = None


class RerankerModelDiagnosticsSchema(_StrictResponseModel):
    schema_version: PublicScalar | None = None
    provider: PublicScalar | None = None
    backend: PublicScalar | None = None
    model: PublicScalar | None = None
    revision: PublicScalar | None = None
    prompt_schema: PublicScalar | None = None
    passage_schema: PublicScalar | None = None
    max_length: PublicScalar | None = None
    batch_size: PublicScalar | None = None
    device: PublicScalar | None = None
    dtype: PublicScalar | None = None
    resolved_model_commit: PublicScalar | None = None
    resolved_tokenizer_commit: PublicScalar | None = None
    score_normalization: PublicScalar | None = None
    fingerprint: PublicScalar | None = None


class RerankerPassageDiagnosticsSchema(_StrictResponseModel):
    schema_value: PublicScalar | None = Field(default=None, alias="schema")
    schema_version: PublicScalar | None = None
    row_count: PublicScalar | None = None
    fingerprint: PublicScalar | None = None


class RerankerDiagnosticsSchema(_StrictResponseModel):
    requested: StrictBool | None = None
    used: StrictBool
    candidate_count: NonNegativeInteger | None = None
    reranked_count: NonNegativeInteger | None = None
    visible_top_k: NonNegativeInteger | None = None
    fallback_reason: SafeDiagnosticText | None = None
    model: RerankerModelDiagnosticsSchema | PublicScalar | None = None
    passages: RerankerPassageDiagnosticsSchema | PublicScalar | None = None


class SearchDiagnosticsSchema(_StrictResponseModel):
    requested_levels: list[Literal["document", "section", "node"]] | None = None
    channels: list[Literal["semantic", "bm25"]] | None = None
    runtime_device: PublicScalar | None = None
    index_revision: RevisionHash | None = None
    bm25_union: Bm25UnionDiagnosticsSchema | None = None
    reranker: RerankerDiagnosticsSchema | None = None


class SearchResultResponseSchema(_StrictResponseModel):
    mode_used: PublicIdentifier
    visible_top_k: PositiveInteger
    candidate_pool_size: NonNegativeInteger
    document_hits: list[CandidateHitSchema]
    node_hits: list[CandidateHitSchema]
    warnings: list[ErrorBodySchema]
    diagnostics: SearchDiagnosticsSchema

    @model_validator(mode="after")
    def validate_candidate_groups(self) -> SearchResultResponseSchema:
        if self.candidate_pool_size != len(self.node_hits):
            raise ValueError("candidate_pool_size must equal the number of node hits")
        if any(hit.match_level != "document" for hit in self.document_hits):
            raise ValueError("document_hits must contain document candidates")
        if any(hit.match_level == "document" for hit in self.node_hits):
            raise ValueError("node_hits must contain node candidates")
        return self


ResponseValue = TypeVar("ResponseValue")


class BatchItemResponseSchema(_StrictResponseModel, Generic[ResponseValue]):
    input_index: NonNegativeInteger
    value: ResponseValue | None = None
    error: ErrorBodySchema | None = None

    @model_validator(mode="after")
    def validate_value_or_error(self) -> BatchItemResponseSchema:
        has_value = "value" in self.model_fields_set
        has_error = "error" in self.model_fields_set
        if (
            has_value == has_error
            or (has_value and self.value is None)
            or (has_error and self.error is None)
        ):
            raise ValueError("batch items require exactly one of value or error")
        return self


class BatchResponseSchema(_StrictResponseModel, Generic[ResponseValue]):
    results: list[BatchItemResponseSchema[ResponseValue]]


class VisualItemSchema(_StrictResponseModel):
    visual_id: PublicIdentifier
    type: PublicIdentifier
    page: PositiveInteger
    caption: PublicText | Literal[""] = ""
    asset_id: StableAssetId | MISSING = MISSING


class NodeDescriptorSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    node_id: SafeNodeId
    document_revision: RevisionHash
    title: PublicText
    summary: PublicText | Literal[""] = ""
    visual_summary: PublicText | None = None
    visual_items: list[VisualItemSchema] | None = None
    has_children: StrictBool


class RenderedPageRefSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    physical_page: PositiveInteger
    render_profile: Literal["png@200dpi"]


class NodeEvidenceValueSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    node_id: SafeNodeId
    document_revision: RevisionHash
    page_refs: list[PageRefSchema] | None = None
    extracted_asset_refs: list[ExtractedAssetRefSchema] | None = None
    line_range: LineRangeRefSchema | None = None

    @model_validator(mode="after")
    def validate_locator_shape(self) -> NodeEvidenceValueSchema:
        supplied = self.model_fields_set
        pdf_fields = {"page_refs", "extracted_asset_refs"}
        if supplied.intersection(pdf_fields):
            if not pdf_fields.issubset(supplied) or "line_range" in supplied:
                raise ValueError("PDF evidence refs require only page and asset refs")
        elif "line_range" not in supplied:
            raise ValueError("Markdown evidence refs require line_range")
        return self


class LineTextBlockSchema(_StrictResponseModel):
    content_type: Literal["text"]
    line_start: PositiveInteger
    line_end: PositiveInteger
    text: StrictString


class LineRangeValueSchema(_StrictResponseModel):
    line_range_ref: LineRangeRefSchema
    blocks: list[LineTextBlockSchema]
    text: StrictString


class ParsedBlockSchema(_StrictResponseModel):
    page: PositiveInteger
    block_id: PublicIdentifier | None = None
    content_type: PublicIdentifier | None = None
    text: StrictString | None = None
    asset_id: StableAssetId | None = None
    bbox: BoundingBox | None = None


class ParsedPageValueSchema(_StrictResponseModel):
    page_ref: PageRefSchema
    text: StrictString | None = None
    blocks: list[ParsedBlockSchema] | None = None
    asset_refs: list[ExtractedAssetRefSchema] | None = None


class ExtractedAssetValueSchema(_StrictResponseModel):
    asset_ref: ExtractedAssetRefSchema
    media_type: MediaType
    metadata: dict[str, JsonValue]
    data_base64: Base64Value

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        projected = _validate_public_json(value, reject_private=True)
        if not isinstance(projected, dict):  # pragma: no cover - typed by Pydantic
            raise ValueError("asset metadata must be an object")
        return projected


class RenderedPageValueSchema(_StrictResponseModel):
    page_ref: PageRefSchema
    rendered_page_ref: RenderedPageRefSchema
    media_type: Literal["image/png"]
    format: Literal["png"]
    dpi: Literal[200]
    render_profile: Literal["png@200dpi"]
    cached: StrictBool
    data_base64: Base64Value


DocumentDescriptorBatchResponseSchema = BatchResponseSchema[DocumentDescriptorSchema]
NodeDescriptorBatchResponseSchema = BatchResponseSchema[NodeDescriptorSchema]
NodeEvidenceBatchResponseSchema = BatchResponseSchema[NodeEvidenceValueSchema]
LineRangesBatchResponseSchema = BatchResponseSchema[LineRangeValueSchema]
ParsedPagesBatchResponseSchema = BatchResponseSchema[ParsedPageValueSchema]
ExtractedAssetsBatchResponseSchema = BatchResponseSchema[ExtractedAssetValueSchema]
RenderedPagesBatchResponseSchema = BatchResponseSchema[RenderedPageValueSchema]


class RootNodesResponseSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    root_node_ids: list[SafeNodeId]
    next_cursor: Cursor | None = None


class NodeGuideItemSchema(_StrictResponseModel):
    node_id: SafeNodeId
    summary: PublicText | Literal[""]
    visual_summary: PublicText | MISSING = MISSING


class NodeGuideResponseSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    parent: NodeGuideItemSchema | None
    node: NodeGuideItemSchema
    children: list[NodeGuideItemSchema]
    next_cursor: Cursor | None


class TreeNodeResponseSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    node_id: SafeNodeId
    document_revision: RevisionHash
    title: PublicText
    summary: PublicText | Literal[""] = ""
    visual_summary: PublicText | None = None
    visual_items: list[VisualItemSchema] | None = None
    has_children: StrictBool
    nodes: list[TreeNodeResponseSchema] | None = None


class RootNodeResponseSchema(_StrictResponseModel):
    node_id: SafeNodeId
    title: PublicText
    summary: PublicText | Literal[""] = ""
    visual_summary: PublicText | None = None
    visual_items: list[VisualItemSchema] | None = None
    has_children: StrictBool


class DocumentTreeResponseSchema(_StrictResponseModel):
    doc_id: ManagedDocId
    document_revision: RevisionHash
    requires_navigation: StrictBool
    estimated_tokens: NonNegativeInteger
    tree: list[TreeNodeResponseSchema] | None = None
    root_nodes: list[RootNodeResponseSchema] | None = None

    @model_validator(mode="after")
    def validate_tree_presence(self) -> DocumentTreeResponseSchema:
        tree_supplied = "tree" in self.model_fields_set
        if self.requires_navigation and tree_supplied:
            raise ValueError("tree must be omitted when navigation is required")
        root_nodes_supplied = "root_nodes" in self.model_fields_set
        if self.requires_navigation and (not root_nodes_supplied or self.root_nodes is None):
            raise ValueError("root_nodes is required when navigation is required")
        if not self.requires_navigation and root_nodes_supplied:
            raise ValueError("root_nodes is only returned when navigation is required")
        if not self.requires_navigation and (not tree_supplied or self.tree is None):
            raise ValueError("tree is required when navigation is not required")
        return self


__all__ = [
    "AgentDocumentListResponseSchema",
    "BatchItemResponseSchema",
    "BatchResponseSchema",
    "CandidateHitSchema",
    "DocumentDescriptorSchema",
    "DocumentDescriptorBatchResponseSchema",
    "DocumentDescriptorsRequest",
    "DocumentListResponseSchema",
    "DocumentMutationResponseSchema",
    "DocumentRefSchema",
    "DocumentTreeRequest",
    "DocumentTreeResponseSchema",
    "RootNodeResponseSchema",
    "ErrorBodySchema",
    "ErrorResponseSchema",
    "ExtractedAssetRefSchema",
    "ExtractedAssetsBatchResponseSchema",
    "ExtractedAssetsRequest",
    "LineRangeRefSchema",
    "LineRangesBatchResponseSchema",
    "LineRangesRequest",
    "NodeDescriptorsRequest",
    "NodeDescriptorBatchResponseSchema",
    "NodeEvidenceRefsRequest",
    "NodeEvidenceBatchResponseSchema",
    "NodeGuideItemSchema",
    "NodeGuideRequest",
    "NodeGuideResponseSchema",
    "NodeRefSchema",
    "PageRefSchema",
    "ParsedPagesRequest",
    "ParsedPagesBatchResponseSchema",
    "RenderedPagesRequest",
    "RenderedPagesBatchResponseSchema",
    "RootNodesRequest",
    "RootNodesResponseSchema",
    "SearchRequestSchema",
    "SearchResultResponseSchema",
]

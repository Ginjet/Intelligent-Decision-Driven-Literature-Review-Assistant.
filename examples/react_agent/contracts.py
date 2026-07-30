"""Strict model-facing contracts for one Agent run."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DocumentRef(StrictModel):
    doc_id: str = Field(min_length=1)
    document_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class NodeRef(DocumentRef):
    node_id: str = Field(min_length=1)


class PageRef(DocumentRef):
    physical_page: int = Field(ge=1)


class LineRangeRef(DocumentRef):
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_order(self) -> LineRangeRef:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class AssetRef(DocumentRef):
    asset_id: str = Field(min_length=1)


class QueryPlan(StrictModel):
    standalone_query: str = Field(min_length=1)
    required_aspects: list[str] = Field(min_length=1)
    preserved_terms: list[str] = Field(default_factory=list)
    subqueries: list[str] = Field(default_factory=list)
    lexical_sensitive: bool = False
    visual_intent: bool = False


class EvidenceAssessment(StrictModel):
    sufficient: bool
    covered_aspects: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    needs_visual: bool = False


class ToolCall(StrictModel):
    call_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, object]


class ImageInput(StrictModel):
    media_type: str = Field(pattern=r"^image/")
    data_base64: str = Field(min_length=1, exclude=True)
    observation_id: str = Field(pattern=r"^obs_[0-9]{3,}$")


class ToolObservation(StrictModel):
    payload: dict[str, object]
    images: list[ImageInput] = Field(default_factory=list)
    made_progress: bool


class Citation(StrictModel):
    citation_id: str = Field(pattern=r"^cite_[0-9]{3,}$")
    source_kind: Literal[
        "markdown_lines", "pdf_page", "rendered_page", "asset"
    ]
    doc_id: str = Field(min_length=1)
    document_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    document_name: str = Field(min_length=1)
    node_id: str | None = None
    physical_page: int | None = Field(default=None, ge=1)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    asset_id: str | None = None


class AnswerBlock(StrictModel):
    text: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)
    claim_type: Literal["direct", "inference"]


class FinalAnswer(StrictModel):
    status: Literal["answered", "insufficient_evidence"]
    answer_blocks: list[AnswerBlock] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    covered_aspects: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)
    unresolved_conflicts: list[str] = Field(default_factory=list)


__all__ = [
    "AnswerBlock",
    "AssetRef",
    "Citation",
    "DocumentRef",
    "EvidenceAssessment",
    "FinalAnswer",
    "ImageInput",
    "LineRangeRef",
    "NodeRef",
    "PageRef",
    "QueryPlan",
    "StrictModel",
    "ToolCall",
    "ToolObservation",
]

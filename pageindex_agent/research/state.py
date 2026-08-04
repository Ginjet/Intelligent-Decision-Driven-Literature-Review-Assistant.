"""Per-turn registries that make evidence and citation rules executable."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import re
from typing import Any

from ..domain import CitationSnapshot, DocumentSummary, TurnRequest


_PROVIDER_CITATION_RE = re.compile(
    r"\ue000cite(?P<references>(?:\ue002[^\ue001]+)+)\ue001"
)
_PROVIDER_OBSERVATION_RE = re.compile(r"\ue002(obs_[0-9]{3,})")


class ResearchContractError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.public_message = message
        self.retryable = retryable


class RefRegistry:
    def __init__(self, scope_doc_ids: list[str]):
        self.scope_doc_ids = set(scope_doc_ids)
        self.pinned_revisions: dict[str, str] = {}

    def accept(self, ref: dict[str, Any]) -> dict[str, Any]:
        doc_id = ref.get("doc_id")
        revision = ref.get("document_revision")
        if not isinstance(doc_id, str) or doc_id not in self.scope_doc_ids:
            raise ResearchContractError("internal_error", "Research returned a reference outside the frozen scope.")
        if not isinstance(revision, str):
            raise ResearchContractError("internal_error", "Research returned a reference without a revision.")
        current = self.pinned_revisions.get(doc_id)
        if current is None:
            self.pinned_revisions[doc_id] = revision
        elif current != revision:
            raise ResearchContractError("stale_revision", "A document changed during this turn.")
        return dict(ref)


@dataclass(slots=True)
class Candidate:
    candidate_id: str
    ref: dict[str, Any]
    match_level: str
    summary: str = ""


@dataclass(slots=True)
class Observation:
    observation_id: str
    source_kind: str
    source_ref: dict[str, Any]
    text: str
    document_name: str
    metadata: dict[str, Any] = field(default_factory=dict)
    attachment_refs: list[str] = field(default_factory=list)


class ObservationRegistry:
    def __init__(self):
        self.items: dict[str, Observation] = {}
        self._by_identity: dict[tuple[object, ...], Observation] = {}

    @staticmethod
    def _identity(source_kind: str, source_ref: Mapping[str, Any]) -> tuple[object, ...]:
        return (
            source_kind,
            source_ref.get("doc_id"),
            source_ref.get("document_revision"),
            source_ref.get("node_id"),
            source_ref.get("physical_page"),
            source_ref.get("start_line"),
            source_ref.get("end_line"),
            source_ref.get("asset_id"),
        )

    def find(
        self, source_kind: str, source_ref: Mapping[str, Any]
    ) -> Observation | None:
        return self._by_identity.get(self._identity(source_kind, source_ref))

    def add(
        self,
        *,
        source_kind: str,
        source_ref: dict[str, Any],
        text: str,
        document_name: str,
        metadata: dict[str, Any] | None = None,
        attachment_refs: list[str] | None = None,
    ) -> Observation:
        identity = self._identity(source_kind, source_ref)
        current = self._by_identity.get(identity)
        if current is not None:
            return current
        observation = Observation(
            observation_id=f"obs_{len(self.items) + 1:03d}",
            source_kind=source_kind,
            source_ref=dict(source_ref),
            text=text,
            document_name=document_name,
            metadata=dict(metadata or {}),
            attachment_refs=list(attachment_refs or []),
        )
        self.items[observation.observation_id] = observation
        self._by_identity[identity] = observation
        return observation

    def context(self) -> list[dict[str, Any]]:
        return [
            {
                "observation_id": item.observation_id,
                "source_kind": item.source_kind,
                "text": item.text,
                "source_ref": _model_ref(item.source_ref),
                "metadata": item.metadata,
                "attachment_refs": item.attachment_refs,
            }
            for item in self.items.values()
        ]


def normalize_answer_evidence(
    text: str,
    evidence_ids: Sequence[str],
    observations: ObservationRegistry,
) -> tuple[str, list[str]]:
    """Normalize provider inline citations into the Agent evidence contract."""

    provider_ids = [
        observation_id
        for match in _PROVIDER_CITATION_RE.finditer(text)
        for observation_id in _PROVIDER_OBSERVATION_RE.findall(
            match.group("references")
        )
        if observation_id in observations.items
    ]
    merged_ids = list(dict.fromkeys([*evidence_ids, *provider_ids]))
    clean_text = _PROVIDER_CITATION_RE.sub("", text).strip()
    return clean_text, merged_ids


def _safe_ref(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project only public identity and locator fields into model context."""

    allowed = {
        "doc_id",
        "document_revision",
        "node_id",
        "physical_page",
        "start_line",
        "end_line",
        "asset_id",
    }
    return {key: value[key] for key in allowed if key in value}


def _model_ref(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project only locators the model needs to choose tools and cite evidence."""

    allowed = {
        "doc_id",
        "node_id",
        "physical_page",
        "start_line",
        "end_line",
        "asset_id",
    }
    return {key: value[key] for key in allowed if key in value}


class CitationRegistry:
    def __init__(self, observations: ObservationRegistry):
        self.observations = observations
        self._by_observation: dict[str, CitationSnapshot] = {}
        self._by_identity: dict[tuple[object, ...], CitationSnapshot] = {}

    @staticmethod
    def _identity(source_kind: str, ref: Mapping[str, Any]) -> tuple[object, ...]:
        """Use the public locator, not the observation ID, as citation identity."""

        return (
            source_kind,
            ref.get("doc_id"),
            ref.get("document_revision"),
            ref.get("physical_page"),
            ref.get("start_line"),
            ref.get("end_line"),
            ref.get("asset_id"),
        )

    def citations_for(self, evidence_ids: list[str]) -> list[CitationSnapshot]:
        citations: list[CitationSnapshot] = []
        seen_evidence_ids: set[str] = set()
        seen_citation_ids: set[str] = set()
        for evidence_id in evidence_ids:
            if evidence_id in seen_evidence_ids:
                continue
            seen_evidence_ids.add(evidence_id)
            try:
                observation = self.observations.items[evidence_id]
            except KeyError as exc:
                raise ResearchContractError("invalid_model_output", "The answer cited unavailable evidence.") from exc
            ref = observation.source_ref
            citation = self._by_observation.get(evidence_id)
            if citation is None:
                identity = self._identity(observation.source_kind, ref)
                citation = self._by_identity.get(identity)
            if citation is None:
                citation = CitationSnapshot(
                    citation_id=f"cite_{len(self._by_identity) + 1:03d}",
                    doc_id=str(ref["doc_id"]),
                    document_revision=str(ref["document_revision"]),
                    document_name=observation.document_name,
                    source_kind=observation.source_kind,
                    node_id=ref.get("node_id"),
                    physical_page=ref.get("physical_page"),
                    start_line=ref.get("start_line"),
                    end_line=ref.get("end_line"),
                    asset_id=ref.get("asset_id"),
                    availability="current",
                )
                self._by_identity[self._identity(observation.source_kind, ref)] = citation
            self._by_observation[evidence_id] = citation
            if citation.citation_id in seen_citation_ids:
                continue
            seen_citation_ids.add(citation.citation_id)
            citations.append(citation)
        return citations


@dataclass(slots=True)
class ResearchContext:
    request: TurnRequest
    documents_by_id: dict[str, DocumentSummary]
    refs: RefRegistry
    candidates: list[Candidate] = field(default_factory=list)
    observations: ObservationRegistry = field(default_factory=ObservationRegistry)
    page_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    asset_refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    candidate_pool_id: str | None = None
    candidate_cursor: int = 0
    candidate_total: int = 0
    candidate_visible_top_k: int = 0
    search_query: str | None = None
    pageindex_warnings: list[dict[str, Any]] = field(default_factory=list)
    tool_errors: list[dict[str, Any]] = field(default_factory=list)
    latest_navigation: dict[str, Any] | None = None
    executed_tool_calls: set[tuple[str, str]] = field(default_factory=set)
    vision_enabled: bool = False
    action_count: int = 0
    no_progress_count: int = 0

    @classmethod
    def create(cls, request: TurnRequest) -> ResearchContext:
        return cls(
            request=request,
            documents_by_id={document.doc_id: document for document in request.documents},
            refs=RefRegistry(request.scope_doc_ids),
        )

    def document_name(self, doc_id: str) -> str:
        document = self.documents_by_id.get(doc_id)
        return document.doc_name if document else doc_id

    def record_tool_result(self, name: str, result: Mapping[str, Any]) -> None:
        warnings = result.get("warnings")
        if isinstance(warnings, list):
            self.pageindex_warnings = [
                dict(item) for item in warnings if isinstance(item, Mapping)
            ]
        error = result.get("error")
        if isinstance(error, Mapping):
            self.tool_errors.append(
                {
                    "tool": name,
                    "code": error.get("code", "internal_error"),
                    "message": error.get("message", "Tool execution failed."),
                }
            )

    def model_context(self, plan: object | None = None) -> dict[str, Any]:
        plan_data = plan.model_dump(mode="json") if hasattr(plan, "model_dump") else plan
        return {
            "plan": plan_data,
            "scope": {
                "documents": [
                    {
                        "doc_id": document.doc_id,
                        "doc_name": document.doc_name,
                        "document_type": document.document_type,
                        "page_count": document.page_count,
                        "line_count": document.line_count,
                    }
                    for document in self.documents_by_id.values()
                    if document.doc_id in self.refs.scope_doc_ids
                ],
            },
            "candidate_pool": {
                "pool_id": self.candidate_pool_id,
                "query": self.search_query,
                "candidate_count": self.candidate_total,
                "visible_top_k": self.candidate_visible_top_k,
                "cursor": self.candidate_cursor,
                "remaining": max(self.candidate_total - self.candidate_cursor, 0),
            },
            "candidates": [
                {
                    "candidate_id": item.candidate_id,
                    "match_level": item.match_level,
                    "summary": item.summary,
                }
                for item in self.candidates[: self.candidate_cursor]
            ],
            "registered_refs": {
                "page_refs": [
                    {"page_id": page_id, "ref": _model_ref(ref)}
                    for page_id, ref in self.page_refs.items()
                    if self.observations.find("rendered_page", ref) is None
                ],
                "asset_refs": [
                    {"asset_id": asset_id, "ref": _model_ref(ref)}
                    for asset_id, ref in self.asset_refs.items()
                    if self.observations.find("asset", ref) is None
                ],
            },
            "observations": self.observations.context(),
            "latest_navigation": self.latest_navigation,
            "capabilities": {"vision_enabled": self.vision_enabled},
            "warnings": self.pageindex_warnings[-3:],
            "tool_errors": self.tool_errors[-3:],
            "limits": {
                "actions": self.action_count,
                "remaining_actions": max(
                    self.request.limits.max_actions - self.action_count, 0
                ),
                "no_progress": self.no_progress_count,
                "max_no_progress": self.request.limits.max_no_progress_actions,
            },
        }


__all__ = [
    "Candidate",
    "CitationRegistry",
    "Observation",
    "ObservationRegistry",
    "RefRegistry",
    "ResearchContext",
    "ResearchContractError",
    "normalize_answer_evidence",
]

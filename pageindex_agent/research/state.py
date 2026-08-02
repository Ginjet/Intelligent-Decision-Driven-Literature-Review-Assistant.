"""Per-turn registries that make evidence and citation rules executable."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..domain import CitationSnapshot, DocumentSummary, TurnRequest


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
        return observation

    def context(self) -> list[dict[str, Any]]:
        return [
            {
                "observation_id": item.observation_id,
                "source_kind": item.source_kind,
                "text": item.text,
                "metadata": item.metadata,
                "attachment_refs": item.attachment_refs,
            }
            for item in self.items.values()
        ]


class CitationRegistry:
    def __init__(self, observations: ObservationRegistry):
        self.observations = observations
        self._by_observation: dict[str, CitationSnapshot] = {}

    def citations_for(self, evidence_ids: list[str]) -> list[CitationSnapshot]:
        citations: list[CitationSnapshot] = []
        seen: set[str] = set()
        for evidence_id in evidence_ids:
            if evidence_id in seen:
                continue
            seen.add(evidence_id)
            try:
                observation = self.observations.items[evidence_id]
            except KeyError as exc:
                raise ResearchContractError("invalid_model_output", "The answer cited unavailable evidence.") from exc
            ref = observation.source_ref
            citation = self._by_observation.get(evidence_id)
            if citation is None:
                citation = CitationSnapshot(
                    citation_id=f"cite_{len(self._by_observation) + 1:03d}",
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
                self._by_observation[evidence_id] = citation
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

    def model_context(self, plan: object | None = None) -> dict[str, Any]:
        return {
            "plan": plan.model_dump(mode="json") if hasattr(plan, "model_dump") else plan,
            "candidates": [
                {"candidate_id": item.candidate_id, "match_level": item.match_level, "summary": item.summary}
                for item in self.candidates
            ],
            "observations": self.observations.context(),
            "limits": {"actions": self.action_count, "no_progress": self.no_progress_count},
        }


__all__ = ["Candidate", "CitationRegistry", "Observation", "ObservationRegistry", "RefRegistry", "ResearchContext", "ResearchContractError"]

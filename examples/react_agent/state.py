"""Mutable run state and registries for the ReAct Agent."""

from __future__ import annotations

from dataclasses import dataclass, field

from .citations import CitationRegistry
from .contracts import (
    AssetRef,
    DocumentRef,
    EvidenceAssessment,
    LineRangeRef,
    NodeRef,
    PageRef,
    QueryPlan,
)


@dataclass(slots=True)
class CandidatePool:
    pool_id: str
    query: str
    purpose: str
    node_hits: list[dict[str, object]]
    cursor: int = 0

    def take_next(self, count: int) -> list[dict[str, object]]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("count must be a positive integer")
        start = self.cursor
        self.cursor = min(len(self.node_hits), start + count)
        return self.node_hits[start : self.cursor]


@dataclass(slots=True)
class RefRegistry:
    documents: set[tuple[str, str]] = field(default_factory=set)
    nodes: set[tuple[str, str, str]] = field(default_factory=set)
    pages: set[tuple[str, str, int]] = field(default_factory=set)
    lines: set[tuple[str, str, int, int]] = field(default_factory=set)
    assets: set[tuple[str, str, str]] = field(default_factory=set)

    def add_document(self, ref: DocumentRef) -> None:
        self.documents.add((ref.doc_id, ref.document_revision))

    def require_document(self, ref: DocumentRef) -> None:
        key = (ref.doc_id, ref.document_revision)
        if key not in self.documents:
            raise ValueError(
                "document_ref was not registered from a PageIndex result"
            )

    def add_node(self, ref: NodeRef) -> None:
        self.nodes.add((ref.doc_id, ref.document_revision, ref.node_id))

    def require_node(self, ref: NodeRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.node_id)
        if key not in self.nodes:
            raise ValueError("node_ref was not registered from a PageIndex result")

    def add_page(self, ref: PageRef) -> None:
        self.pages.add((ref.doc_id, ref.document_revision, ref.physical_page))

    def require_page(self, ref: PageRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.physical_page)
        if key not in self.pages:
            raise ValueError("page_ref was not registered from a PageIndex result")

    def add_line(self, ref: LineRangeRef) -> None:
        self.lines.add(
            (ref.doc_id, ref.document_revision, ref.start_line, ref.end_line)
        )

    def require_line(self, ref: LineRangeRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.start_line, ref.end_line)
        if key not in self.lines:
            raise ValueError(
                "line_range_ref was not registered from a PageIndex result"
            )

    def add_asset(self, ref: AssetRef) -> None:
        self.assets.add((ref.doc_id, ref.document_revision, ref.asset_id))

    def require_asset(self, ref: AssetRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.asset_id)
        if key not in self.assets:
            raise ValueError("asset_ref was not registered from a PageIndex result")

    def invalidate_document(self, doc_id: str, revision: str | None = None) -> None:
        """Remove refs made stale by a document revision conflict."""

        def keep(identity: tuple[object, ...]) -> bool:
            if identity[0] != doc_id:
                return True
            return revision is not None and identity[1] != revision

        self.documents = {item for item in self.documents if keep(item)}
        self.nodes = {item for item in self.nodes if keep(item)}
        self.pages = {item for item in self.pages if keep(item)}
        self.lines = {item for item in self.lines if keep(item)}
        self.assets = {item for item in self.assets if keep(item)}


@dataclass(slots=True)
class AgentRunState:
    run_id: str
    original_question: str
    query_plan: QueryPlan | None = None
    candidate_pools: dict[str, CandidatePool] = field(default_factory=dict)
    refs: RefRegistry = field(default_factory=RefRegistry)
    citations: CitationRegistry = field(default_factory=CitationRegistry)
    observed_nodes: dict[tuple[str, str, str], dict[str, object]] = field(
        default_factory=dict
    )
    text_evidence: dict[str, dict[str, object]] = field(default_factory=dict)
    visual_evidence: dict[str, dict[str, object]] = field(default_factory=dict)
    latest_assessment: EvidenceAssessment | None = None
    agent_action_count: int = 0
    no_progress_count: int = 0
    _next_pool_number: int = field(default=1, init=False, repr=False)

    def next_pool_id(self) -> str:
        pool_id = f"pool_{self._next_pool_number:03d}"
        self._next_pool_number += 1
        return pool_id


@dataclass(frozen=True, slots=True)
class ProgressSnapshot:
    pool_cursors: tuple[tuple[str, int], ...]
    observed_node_count: int
    text_evidence_count: int
    visual_evidence_count: int
    covered_aspects: tuple[str, ...]
    conflicts: tuple[str, ...]


def progress_snapshot(state: AgentRunState) -> ProgressSnapshot:
    assessment = state.latest_assessment
    return ProgressSnapshot(
        pool_cursors=tuple(
            sorted(
                (pool_id, pool.cursor)
                for pool_id, pool in state.candidate_pools.items()
            )
        ),
        observed_node_count=len(state.observed_nodes),
        text_evidence_count=len(state.text_evidence),
        visual_evidence_count=len(state.visual_evidence),
        covered_aspects=tuple(
            sorted(assessment.covered_aspects if assessment is not None else [])
        ),
        conflicts=tuple(
            sorted(assessment.conflicts if assessment is not None else [])
        ),
    )


__all__ = [
    "AgentRunState",
    "CandidatePool",
    "ProgressSnapshot",
    "RefRegistry",
    "progress_snapshot",
]

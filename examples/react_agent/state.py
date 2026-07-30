"""Mutable run state and registries for the ReAct Agent."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import json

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
    """Candidate locators returned or validated by PageIndex for this run."""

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
                "document_ref was not registered as a PageIndex candidate locator"
            )

    def add_node(self, ref: NodeRef) -> None:
        self.nodes.add((ref.doc_id, ref.document_revision, ref.node_id))

    def require_node(self, ref: NodeRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.node_id)
        if key not in self.nodes:
            raise ValueError("node_ref was not registered as a PageIndex candidate locator")

    def add_page(self, ref: PageRef) -> None:
        self.pages.add((ref.doc_id, ref.document_revision, ref.physical_page))

    def require_page(self, ref: PageRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.physical_page)
        if key not in self.pages:
            raise ValueError("page_ref was not registered as a PageIndex candidate locator")

    def add_line(self, ref: LineRangeRef) -> None:
        self.lines.add(
            (ref.doc_id, ref.document_revision, ref.start_line, ref.end_line)
        )

    def require_line(self, ref: LineRangeRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.start_line, ref.end_line)
        if key not in self.lines:
            raise ValueError(
                "line_range_ref was not registered as a PageIndex candidate locator"
            )

    def add_asset(self, ref: AssetRef) -> None:
        self.assets.add((ref.doc_id, ref.document_revision, ref.asset_id))

    def require_asset(self, ref: AssetRef) -> None:
        key = (ref.doc_id, ref.document_revision, ref.asset_id)
        if key not in self.assets:
            raise ValueError("asset_ref was not registered as a PageIndex candidate locator")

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
class ObservationRegistry:
    """Store material the Agent has actually read or viewed, before acceptance."""

    _values: dict[str, dict[str, object]] = field(default_factory=dict)
    _identity_to_id: dict[str, str] = field(default_factory=dict)
    _next_number: int = 1

    def add(self, record: Mapping[str, object]) -> tuple[dict[str, object], bool]:
        normalized = deepcopy(dict(record))
        identity = json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        )
        existing_id = self._identity_to_id.get(identity)
        if existing_id is not None:
            return deepcopy(self._values[existing_id]), False
        observation_id = f"obs_{self._next_number:03d}"
        self._next_number += 1
        stored = {"observation_id": observation_id, **normalized}
        self._values[observation_id] = stored
        self._identity_to_id[identity] = observation_id
        return deepcopy(stored), True

    def require(self, observation_id: str) -> dict[str, object]:
        try:
            return deepcopy(self._values[observation_id])
        except KeyError as exc:
            raise ValueError(f"Unknown observation_id: {observation_id}") from exc

    def as_list(self) -> list[dict[str, object]]:
        return [deepcopy(value) for value in self._values.values()]

    def __len__(self) -> int:
        return len(self._values)


@dataclass(slots=True)
class AgentRunState:
    run_id: str
    original_question: str
    query_plan: QueryPlan | None = None
    candidate_pools: dict[str, CandidatePool] = field(default_factory=dict)
    refs: RefRegistry = field(default_factory=RefRegistry)
    observations: ObservationRegistry = field(default_factory=ObservationRegistry)
    citations: CitationRegistry = field(default_factory=CitationRegistry)
    observed_nodes: dict[tuple[str, str, str], dict[str, object]] = field(
        default_factory=dict
    )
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
    observation_count: int
    accepted_evidence_count: int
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
        observation_count=len(state.observations),
        accepted_evidence_count=len(state.citations),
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
    "ObservationRegistry",
    "ProgressSnapshot",
    "RefRegistry",
    "progress_snapshot",
]

"""Citation registration, answer validation, and terminal rendering."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from .contracts import Citation, FinalAnswer


class CitationRegistry:
    """Own citations promoted from observations selected for the final answer."""

    def __init__(self) -> None:
        self._values: dict[str, Citation] = {}
        self._identity_to_id: dict[tuple[object, ...], str] = {}
        self._evidence_to_citations: dict[str, tuple[str, ...]] = {}
        self._next_number = 1

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self) -> Iterator[Citation]:
        return iter(self._values.values())

    @staticmethod
    def _identity(citation: Citation) -> tuple[object, ...]:
        return (
            citation.source_kind,
            citation.doc_id,
            citation.document_revision,
            citation.node_id,
            citation.physical_page,
            citation.start_line,
            citation.end_line,
            citation.asset_id,
        )

    @staticmethod
    def _identity_from_values(values: dict[str, object]) -> tuple[object, ...]:
        return (
            values.get("source_kind"),
            values.get("doc_id"),
            values.get("document_revision"),
            values.get("node_id"),
            values.get("physical_page"),
            values.get("start_line"),
            values.get("end_line"),
            values.get("asset_id"),
        )

    @staticmethod
    def _validate_locator(citation: Citation) -> None:
        if citation.source_kind == "markdown_lines":
            if citation.start_line is None or citation.end_line is None:
                raise ValueError("Markdown citations require a line range")
            if citation.end_line < citation.start_line:
                raise ValueError(
                    "citation end_line must be greater than or equal to start_line"
                )
        elif citation.source_kind in {"pdf_page", "rendered_page"}:
            if citation.physical_page is None:
                raise ValueError("Page citations require physical_page")
        elif citation.asset_id is None or not citation.asset_id.strip():
            raise ValueError("Asset citations require asset_id")

    def add(self, citation: Citation) -> Citation:
        if not isinstance(citation, Citation):
            raise TypeError("citation must be a Citation")
        self._validate_locator(citation)
        identity = self._identity(citation)
        existing_id = self._identity_to_id.get(identity)
        if existing_id is not None:
            return self._values[existing_id]
        existing = self._values.get(citation.citation_id)
        if existing is not None:
            raise ValueError(
                f"citation_id already identifies different evidence: "
                f"{citation.citation_id}"
            )
        self._values[citation.citation_id] = citation
        self._identity_to_id[identity] = citation.citation_id
        try:
            number = int(citation.citation_id.removeprefix("cite_"))
        except ValueError:  # pragma: no cover - enforced by Citation
            number = 0
        self._next_number = max(self._next_number, number + 1)
        return citation

    def create(self, **values: object) -> Citation:
        identity = self._identity_from_values(values)
        existing_id = self._identity_to_id.get(identity)
        if existing_id is not None:
            return self._values[existing_id]
        while f"cite_{self._next_number:03d}" in self._values:
            self._next_number += 1
        citation = Citation.model_validate(
            {
                "citation_id": f"cite_{self._next_number:03d}",
                **values,
            }
        )
        return self.add(citation)

    def require(self, citation_id: str) -> Citation:
        try:
            return self._values[citation_id]
        except KeyError as exc:
            raise ValueError(f"Unknown citation_id: {citation_id}") from exc

    def accept_observation(
        self,
        observation_id: str,
        citation_sources: Sequence[Mapping[str, object]],
    ) -> tuple[Citation, ...]:
        """Promote one observed source set only after the Agent selects it."""

        if not isinstance(observation_id, str) or not observation_id.strip():
            raise ValueError("observation_id must be non-empty")
        existing = self._evidence_to_citations.get(observation_id)
        if existing is not None:
            return tuple(self.require(citation_id) for citation_id in existing)
        if not citation_sources:
            raise ValueError("Observation does not contain a citable source")
        citations: list[Citation] = []
        for source in citation_sources:
            if not isinstance(source, Mapping):
                raise ValueError("Observation citation source must be an object")
            citations.append(self.create(**dict(source)))
        self._evidence_to_citations[observation_id] = tuple(
            citation.citation_id for citation in citations
        )
        return tuple(citations)

    def require_evidence(self, observation_id: str) -> tuple[Citation, ...]:
        try:
            citation_ids = self._evidence_to_citations[observation_id]
        except KeyError as exc:
            raise ValueError(f"Unaccepted evidence_id: {observation_id}") from exc
        return tuple(self.require(citation_id) for citation_id in citation_ids)

    def accepted_evidence(self) -> dict[str, list[str]]:
        return {
            observation_id: list(citation_ids)
            for observation_id, citation_ids in self._evidence_to_citations.items()
        }

    def as_list(self) -> list[dict[str, object]]:
        return [citation.model_dump() for citation in self._values.values()]


def validate_answer(answer: FinalAnswer, registry: CitationRegistry) -> None:
    """Reject answers that claim evidence outside this run's registry."""

    if not isinstance(answer, FinalAnswer):
        raise TypeError("answer must be a FinalAnswer")
    if not isinstance(registry, CitationRegistry):
        raise TypeError("registry must be a CitationRegistry")
    if answer.status == "answered":
        if not answer.answer_blocks:
            raise ValueError("answered responses require at least one answer block")
        if answer.missing_aspects:
            raise ValueError("answered responses must not contain missing_aspects")
    elif not answer.limitations and not answer.missing_aspects:
        raise ValueError(
            "insufficient_evidence requires a limitation or missing aspect"
        )

    for block in answer.answer_blocks:
        if not block.evidence_ids:  # pragma: no cover - enforced by AnswerBlock
            raise ValueError("Every answer block requires at least one evidence_id")
        for evidence_id in block.evidence_ids:
            registry.require_evidence(evidence_id)


def _render_citation(citation: Citation) -> str:
    if citation.source_kind == "markdown_lines":
        return (
            f"{citation.document_name}，第 {citation.start_line}-{citation.end_line} 行"
        )
    if citation.source_kind in {"pdf_page", "rendered_page"}:
        return f"{citation.document_name}，第 {citation.physical_page} 页"
    return f"{citation.document_name}，资产 {citation.asset_id}"


def render_answer(answer: FinalAnswer, registry: CitationRegistry) -> str:
    validate_answer(answer, registry)
    lines: list[str] = []
    for block in answer.answer_blocks:
        marker = "（推断）" if block.claim_type == "inference" else ""
        citations = "；".join(
            _render_citation(citation)
            for evidence_id in block.evidence_ids
            for citation in registry.require_evidence(evidence_id)
        )
        lines.append(f"{marker}{block.text} [{citations}]")
    if answer.status == "insufficient_evidence" and not lines:
        lines.append("证据不足。")
    if answer.limitations:
        lines.append("限制：" + "；".join(answer.limitations))
    if answer.missing_aspects:
        lines.append("缺失方面：" + "；".join(answer.missing_aspects))
    if answer.unresolved_conflicts:
        lines.append("未解决冲突：" + "；".join(answer.unresolved_conflicts))
    return "\n".join(lines)


__all__ = ["CitationRegistry", "render_answer", "validate_answer"]

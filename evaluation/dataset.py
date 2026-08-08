"""Data contracts and loaders for the Ragas evaluation.

The collect side projects ONLY ``case_id`` and ``input.question_zh`` from the
gold dataset.  The score side loads the full gold.  These two loader families
are deliberately separate so the collect process never carries reference
answers, claims, evidence quotes, paper/page locators, or ``why_unanswerable``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest().upper()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _json_hash(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


EVALUATION_PROTOCOL_VERSION = "ragas-0.4.3-collections.v2"


# ---------------------------------------------------------------------------
# collect-side objects (no gold fields)
# ---------------------------------------------------------------------------


class CaseInput(StrictModel):
    case_id: str = Field(pattern=r"^Q[0-9]{4}$")
    question_zh: str = Field(min_length=1)


class CorpusDocument(StrictModel):
    paper_id: str = Field(min_length=1)
    source_file: Path
    title: str = ""
    physical_page_count: int | None = Field(default=None, ge=0)
    sha256: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")


class CaseFilter(StrictModel):
    case_ids: list[str] = Field(default_factory=list)
    case_id_file: Path | None = None
    limit: int | None = Field(default=None, ge=1)
    selected_count: int | None = None


class FailureEnvelope(StrictModel):
    code: str = Field(min_length=1)
    retryable: bool = False
    public_message: str = ""


class CitationAudit(StrictModel):
    citation_id: str
    doc_id: str
    document_revision: str
    document_name: str = ""
    source_kind: str
    physical_page: int | None = None
    start_line: int | None = None
    end_line: int | None = None
    availability: str = "current"


class AnswerBlockAudit(StrictModel):
    text: str
    source: str
    citation_ids: list[str] = Field(default_factory=list)


class CollectedCase(StrictModel):
    """One collected, immutable Agent execution record (no gold content)."""

    case_id: str = Field(pattern=r"^Q[0-9]{4}$")
    question_zh: str = Field(min_length=1)
    conversation_id: str = ""
    turn_id: str = ""
    attempt_id: str = ""
    gateway_status: str = Field(min_length=1)
    outcome: str | None = None
    research_status: str | None = None
    assistant_content: str = ""
    citations: list[CitationAudit] = Field(default_factory=list)
    answer_blocks: list[AnswerBlockAudit] = Field(default_factory=list)
    started_at: str = ""
    finished_at: str | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0)
    failure: FailureEnvelope | None = None
    checkpoint_digest: str = ""
    checkpoint_revision_fingerprint: str = ""
    record_status: Literal[
        "completed",
        "agent_failure",
        "evidence_unavailable",
        "collection_error",
    ] = "collection_error"
    retrieved_contexts: list[str] = Field(default_factory=list)
    retrieved_context_ids: list[str] = Field(default_factory=list)
    retrieved_audit: list[dict[str, Any]] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.record_status in {
            "completed",
            "agent_failure",
            "evidence_unavailable",
            "collection_error",
        }


class RunManifest(StrictModel):
    run_id: str = Field(min_length=1)
    protocol_version: str = Field(min_length=1)
    evaluation_protocol_version: str = Field(min_length=1)
    dataset_id: str = ""
    dataset_sha256: str = ""
    corpus_sha256: str = ""
    git_revision: str = ""
    agent_model: str = ""
    judge_profile: dict[str, Any] = Field(default_factory=dict)
    ports: dict[str, int] = Field(default_factory=dict)
    isolation: dict[str, str] = Field(default_factory=dict)
    case_filter: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=600, gt=0)
    poll_interval_seconds: float = Field(default=2.0, gt=0)
    # Judge-phase concurrency; None means unlimited. Collection is serial
    # regardless (workspace gateway rejects concurrent turns with a 409).
    max_concurrency: int | None = Field(default=None, ge=1)
    provider_retries: int = Field(default=2, ge=0)
    started_at: str = ""
    finished_at: str | None = None
    failure_summary: dict[str, int] = Field(default_factory=dict)
    metrics: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# score-side objects (full gold)
# ---------------------------------------------------------------------------


class GoldEvidence(StrictModel):
    paper_id: str
    pdf_page: int | None = None
    printed_page: int | None = None
    section: str = ""
    evidence_type: str = ""
    source_label: str = ""
    quote_en: str = ""
    supports_claims: list[str] = Field(default_factory=list)
    insufficiency: str = ""


class GoldEvidenceSet(StrictModel):
    set_id: str = Field(min_length=1)
    evidence: list[GoldEvidence] = Field(default_factory=list)


class GoldClaim(StrictModel):
    claim_id: str = Field(min_length=1)
    text_zh: str = ""
    critical: bool = False


class GoldCase(StrictModel):
    case_id: str = Field(pattern=r"^Q[0-9]{4}$")
    answerability: Literal["answerable", "unanswerable"]
    reference_answer_zh: str = ""
    claims: list[GoldClaim] = Field(default_factory=list)
    evidence_sets: list[GoldEvidenceSet] = Field(default_factory=list)
    why_unanswerable: str = ""
    closest_context_for_unanswerable: list[GoldEvidence] = Field(default_factory=list)

    @property
    def answerable(self) -> bool:
        return self.answerability == "answerable"

    @property
    def evidence_types(self) -> list[str]:
        seen: list[str] = []
        for item in self.evidence_sets:
            for evidence in item.evidence:
                if evidence.evidence_type and evidence.evidence_type not in seen:
                    seen.append(evidence.evidence_type)
        return seen


class ScoreInputs(StrictModel):
    case_id: str
    user_input: str
    response: str
    reference: str
    retrieved_contexts: list[str]


class MetricValue(StrictModel):
    metric: str = Field(min_length=1)
    value: float | None = Field(default=None, ge=0, le=1)
    status: Literal[
        "numeric",
        "not_applicable",
        "score_error",
        "agent_failure",
        "evidence_unavailable",
    ] = "numeric"
    reason: str | None = None
    traces: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    retries: int = 0

    @property
    def is_numeric(self) -> bool:
        return self.status == "numeric" and self.value is not None


class GoldEvidenceAudit(StrictModel):
    """Gold evidence projected for audit/stratification only."""

    set_id: str
    paper_id: str
    pdf_page: int | None = None
    evidence_type: str = ""
    quote_en: str = ""
    supports_claims: list[str] = Field(default_factory=list)


class SemanticRefusalVerdict(StrictModel):
    """Structured verdict from the semantic refusal judge (rubric v1)."""

    refused_semantically: bool
    asserts_definite_conclusion: bool
    reason: str


class ScoredCase(StrictModel):
    case_id: str
    record_status: str
    answerability: Literal["answerable", "unanswerable"] = "answerable"
    correct_refusal: bool | None = None
    false_refusal: bool = False
    refusal_detected: bool = False
    refusal_basis: Literal["structural", "semantic", "none", "error"] | None = None
    refusal_verdict: SemanticRefusalVerdict | None = None
    refusal_judge_error: str | None = None
    citation_locator_hits: int = 0
    citation_locator_total: int = 0
    elapsed_seconds: float | None = None
    metrics: list[MetricValue] = Field(default_factory=list)
    gold_evidence_audit: list[GoldEvidenceAudit] = Field(default_factory=list)
    score_error_summary: str | None = None


# ---------------------------------------------------------------------------
# dataset & corpus loading
# ---------------------------------------------------------------------------


def _load_json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read dataset JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError("dataset root must be a JSON object")
    return value


def load_case_inputs(
    path: str | Path,
    *,
    case_ids: Sequence[str] | None = None,
    case_id_file: str | Path | None = None,
    limit: int | None = None,
) -> tuple[list[CaseInput], str]:
    """Project only ``id`` and ``input.question_zh`` from the gold dataset.

    Raises on empty questions, duplicate IDs, or cases missing question_zh.
    Returns ``(cases, dataset_sha256)``.  Never loads gold fields.
    """
    root = _load_json(path)
    raw_cases = root.get("test_cases")
    if not isinstance(raw_cases, list):
        raise ValueError("dataset has no test_cases array")
    selected: list[CaseInput] = []
    seen: set[str] = set()
    filters: set[str] = set(case_ids or ())
    if case_id_file is not None:
        filters.update(_load_case_id_file(case_id_file))
    for raw in raw_cases:
        if not isinstance(raw, Mapping):
            raise ValueError("test case must be a JSON object")
        case_id = str(raw.get("id", ""))
        if not case_id:
            raise ValueError("test case has no id")
        if case_id in seen:
            raise ValueError(f"duplicate case id: {case_id}")
        seen.add(case_id)
        if filters and case_id not in filters:
            continue
        raw_input = raw.get("input")
        if not isinstance(raw_input, Mapping):
            raise ValueError(f"case {case_id} has no input object")
        question = str(raw_input.get("question_zh", ""))
        if not question.strip():
            raise ValueError(f"case {case_id} has an empty question_zh")
        selected.append(
            CaseInput(case_id=case_id, question_zh=question.strip())
        )
        if limit is not None and len(selected) >= limit:
            break
    digest = sha256_file(path)
    return selected, digest


def _load_case_id_file(path: str | Path) -> set[str]:
    resolved = Path(path)
    try:
        lines = resolved.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Could not read case-id file: {resolved}") from exc
    ids: set[str] = set()
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if not value.startswith("Q") or len(value) != 5 or not value[1:].isdigit():
            raise ValueError(f"invalid case id in filter file: {value}")
        ids.add(value)
    return ids


def load_corpus(manifest_path: str | Path, corpus_root: str | Path) -> tuple[list[CorpusDocument], str]:
    """Load and fingerprint the corpus declared by the dataset manifest."""
    root = _load_json(manifest_path)
    raw_corpus = root.get("corpus")
    if not isinstance(raw_corpus, list):
        raise ValueError("manifest has no corpus array")
    root_path = Path(corpus_root)
    documents: list[CorpusDocument] = []
    for raw in raw_corpus:
        if not isinstance(raw, Mapping):
            raise ValueError("corpus entry must be a JSON object")
        paper_id = str(raw.get("paper_id", ""))
        source_file = str(raw.get("source_file", ""))
        if not paper_id or not source_file:
            raise ValueError("corpus entry must have paper_id and source_file")
        resolved = root_path / source_file
        if not resolved.is_file():
            raise ValueError(f"corpus file not found: {resolved}")
        documents.append(
            CorpusDocument(
                paper_id=paper_id,
                source_file=resolved,
                title=str(raw.get("title", "")),
                physical_page_count=raw.get("physical_page_count"),
                sha256=sha256_file(resolved),
            )
        )
    if not documents:
        raise ValueError("manifest declares an empty corpus")
    corpus_hash = _json_hash(
        {
            "corpus": [
                {
                    "paper_id": item.paper_id,
                    "source_file": str(item.source_file),
                    "sha256": item.sha256,
                }
                for item in documents
            ]
        }
    )
    return documents, corpus_hash


def load_gold(path: str | Path) -> list[GoldCase]:
    """Load the full gold for the score side (after collection is done)."""
    root = _load_json(path)
    raw_cases = root.get("test_cases")
    if not isinstance(raw_cases, list):
        raise ValueError("dataset has no test_cases array")
    cases: list[GoldCase] = []
    for raw in raw_cases:
        if not isinstance(raw, Mapping):
            continue
        case_id = str(raw.get("id", ""))
        raw_gold = raw.get("gold")
        if not isinstance(raw_gold, Mapping):
            raise ValueError(f"case {case_id} has no gold object")
        cases.append(
            GoldCase(
                case_id=case_id,
                answerability=raw_gold.get("answerability", "answerable"),
                reference_answer_zh=str(raw_gold.get("reference_answer_zh", "")),
                claims=[
                    GoldClaim.model_validate(item)
                    for item in raw_gold.get("claims", [])
                    if isinstance(item, Mapping)
                ],
                evidence_sets=[
                    GoldEvidenceSet.model_validate(item)
                    for item in raw_gold.get("evidence_sets", [])
                    if isinstance(item, Mapping)
                ],
                why_unanswerable=str(raw_gold.get("why_unanswerable", "")),
                closest_context_for_unanswerable=[
                    GoldEvidence.model_validate(item)
                    for item in raw_gold.get("closest_context_for_unanswerable", [])
                    if isinstance(item, Mapping)
                ],
            )
        )
    return cases


UNANSWERABLE_REFUSAL_REFERENCE = "根据当前语料无法确定该问题的答案。"


def gold_evidence_audit(gold: GoldCase) -> list[GoldEvidenceAudit]:
    """Preserve every gold evidence set in original order for audit/stratification."""
    audit: list[GoldEvidenceAudit] = []
    for item in gold.evidence_sets:
        for evidence in item.evidence:
            audit.append(
                GoldEvidenceAudit(
                    set_id=item.set_id,
                    paper_id=evidence.paper_id,
                    pdf_page=evidence.pdf_page,
                    evidence_type=evidence.evidence_type,
                    quote_en=evidence.quote_en,
                    supports_claims=list(evidence.supports_claims),
                )
            )
    return audit


__all__ = [
    "AnswerBlockAudit",
    "CaseFilter",
    "CaseInput",
    "CitationAudit",
    "CollectedCase",
    "CorpusDocument",
    "EVALUATION_PROTOCOL_VERSION",
    "FailureEnvelope",
    "GoldCase",
    "GoldClaim",
    "GoldEvidence",
    "GoldEvidenceAudit",
    "GoldEvidenceSet",
    "MetricValue",
    "RunManifest",
    "ScoredCase",
    "ScoreInputs",
    "SemanticRefusalVerdict",
    "UNANSWERABLE_REFUSAL_REFERENCE",
    "gold_evidence_audit",
    "load_case_inputs",
    "load_corpus",
    "load_gold",
    "sha256_file",
    "utc_now",
]

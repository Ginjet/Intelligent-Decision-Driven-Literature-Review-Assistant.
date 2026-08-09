"""Strict contracts for question-reference auditing, validation, and publication."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PaperReference(StrictModel):
    paper_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list, max_length=16)


class QuestionReferenceInput(StrictModel):
    case_id: str = Field(min_length=1)
    original_question_zh: str = Field(min_length=1)
    answerability: Literal["answerable", "unanswerable"]
    reference_answer_zh: str | None = None
    claims: list[dict[str, Any]] = Field(default_factory=list, max_length=64)
    evidence_contexts: list[dict[str, Any]] = Field(default_factory=list, max_length=256)
    why_unanswerable: str | None = None
    target_paper_ids: list[str] = Field(min_length=1, max_length=16)
    target_papers: list[PaperReference] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_papers(self) -> "QuestionReferenceInput":
        ids = self.target_paper_ids
        if len(ids) != len(set(ids)):
            raise ValueError("target_paper_ids must be unique")
        paper_ids = [item.paper_id for item in self.target_papers]
        if ids != paper_ids:
            raise ValueError("target_paper_ids must match target_papers in the same stable order")
        return self


class ReferentChange(StrictModel):
    kind: Literal["paper", "method", "author", "contextual_subject"]
    original_expression: str = Field(min_length=1, max_length=500)
    replacement_expression: str = Field(min_length=1, max_length=500)
    target_paper_ids: list[str] = Field(default_factory=list, max_length=16)


class RewriteDecision(StrictModel):
    case_id: str = Field(min_length=1)
    decision: Literal["unchanged", "rewrite_referent", "unresolved"]
    candidate_question_zh: str | None = Field(default=None, max_length=4000)
    referent_changes: list[ReferentChange] = Field(default_factory=list, max_length=32)
    reason: str = Field(min_length=1, max_length=4000)
    audit_findings: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_decision(self) -> "RewriteDecision":
        if self.decision == "unchanged":
            if self.candidate_question_zh is not None or self.referent_changes:
                raise ValueError("unchanged decisions cannot carry a candidate or referent changes")
        elif self.decision == "rewrite_referent":
            if not self.candidate_question_zh or not self.candidate_question_zh.strip():
                raise ValueError("rewrite_referent requires a non-empty candidate")
            if not self.referent_changes:
                raise ValueError("rewrite_referent requires at least one referent change")
        elif self.decision == "unresolved":
            if self.candidate_question_zh is not None or self.referent_changes:
                raise ValueError("unresolved decisions cannot carry a candidate or referent changes")
        return self


class ValidationChecks(StrictModel):
    self_contained: bool
    target_alignment: bool
    semantic_equivalence: bool
    answerability_preserved: bool
    no_answer_leakage: bool
    referent_only_edit: bool

    def all_true(self) -> bool:
        return all(
            (
                self.self_contained,
                self.target_alignment,
                self.semantic_equivalence,
                self.answerability_preserved,
                self.no_answer_leakage,
                self.referent_only_edit,
            )
        )


class ValidationIssue(StrictModel):
    code: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=2000)
    rewrite_guidance: str = Field(default="", max_length=2000)


class ValidationDecision(StrictModel):
    case_id: str = Field(min_length=1)
    verdict: Literal["pass", "fail", "unresolved"]
    checks: ValidationChecks
    issues: list[ValidationIssue] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_verdict(self) -> "ValidationDecision":
        if self.verdict == "pass":
            if not self.checks.all_true() or self.issues:
                raise ValueError("pass requires every check true and no issues")
        elif self.verdict == "fail":
            if self.checks.all_true() or not self.issues:
                raise ValueError("fail requires at least one failing check and a structured issue")
        elif self.verdict == "unresolved" and not self.issues:
            raise ValueError("unresolved validation requires a structured issue")
        return self


CaseStatus = Literal[
    "pending_audit",
    "pending_validation",
    "passed",
    "retryable_rewrite",
    "unresolved",
]


class CaseState(StrictModel):
    case_id: str = Field(min_length=1)
    status: CaseStatus = "pending_audit"
    attempt_count: int = Field(default=0, ge=0, le=3)
    final_question_zh: str | None = None
    latest_decision: RewriteDecision | None = None
    latest_validation: ValidationDecision | None = None
    updated_at: str = Field(default_factory=utc_now)


class RewriteAttempt(StrictModel):
    attempt_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    attempt_number: int = Field(ge=1, le=3)
    status: Literal["recorded", "parse_failed", "provider_failed"]
    decision: RewriteDecision | None = None
    previous_issues: list[ValidationIssue] = Field(default_factory=list, max_length=64)
    request_id: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    error_summary: str = ""
    created_at: str = Field(default_factory=utc_now)


class ValidationAttempt(StrictModel):
    attempt_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    attempt_number: int = Field(ge=1, le=3)
    status: Literal["recorded", "parse_failed", "provider_failed"]
    candidate_question_zh: str
    validation: ValidationDecision | None = None
    request_id: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    error_summary: str = ""
    created_at: str = Field(default_factory=utc_now)


class RunManifest(StrictModel):
    run_id: str = Field(min_length=1)
    created_at: str = Field(default_factory=utc_now)
    started_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None
    status: Literal["running", "completed", "interrupted", "publication_failed"] = "running"
    dataset_path: str = Field(min_length=1)
    manifest_path: str = Field(min_length=1)
    dataset_sha256: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    manifest_sha256: str = Field(pattern=r"^[0-9A-Fa-f]{64}$")
    git_revision: str = ""
    git_branch: str = ""
    profile_name: str = Field(min_length=1)
    profile_fingerprint: str = Field(min_length=1)
    profile: dict[str, Any] = Field(default_factory=dict)
    prompt_version: str = Field(min_length=1)
    prompt_hashes: dict[str, str] = Field(default_factory=dict)
    case_count: int = Field(default=0, ge=0)
    passed_count: int = Field(default=0, ge=0)
    unresolved_count: int = Field(default=0, ge=0)
    retryable_count: int = Field(default=0, ge=0)


class PublicationCheck(StrictModel):
    run_id: str = Field(min_length=1)
    can_publish: bool = False
    passed_count: int = Field(ge=0)
    unresolved_count: int = Field(ge=0)
    active_dataset_sha256: str = Field(min_length=64)
    active_manifest_sha256: str = Field(min_length=64)
    candidate_dataset_sha256: str = Field(min_length=64)
    candidate_manifest_sha256: str = Field(min_length=64)
    only_question_zh_changed: bool = False
    case_order_preserved: bool = False
    answerability_statistics_preserved: bool = False
    representative_cases_passed: bool = False
    archive_ready: bool = False
    checks: list[dict[str, Any]] = Field(default_factory=list, max_length=64)


__all__ = [
    "CaseState",
    "CaseStatus",
    "PaperReference",
    "PublicationCheck",
    "QuestionReferenceInput",
    "ReferentChange",
    "RewriteAttempt",
    "RewriteDecision",
    "RunManifest",
    "ValidationAttempt",
    "ValidationChecks",
    "ValidationDecision",
    "ValidationIssue",
    "utc_now",
]

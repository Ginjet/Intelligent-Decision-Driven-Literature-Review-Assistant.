"""Contract tests for macro/stratified reporting, resume, and atomic publish."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluation.dataset import CollectedCase, MetricValue, RunManifest, ScoredCase
from evaluation.report import (
    build_report_markdown,
    publish_report,
    stratify,
    summarize_cases,
    summarize_scores,
)


def _manifest() -> RunManifest:
    return RunManifest(
        run_id="run-test",
        protocol_version="ragas-evaluation-protocol.v1",
        evaluation_protocol_version="ragas-0.4.3-collections.v2",
        dataset_sha256="X" * 64,
        corpus_sha256="Y" * 64,
        git_revision="abc1234",
        judge_profile={"model": "deepseek-v4-pro", "judge_tier": "baseline"},
    )


def _scored(case_id: str, *, answerable: bool = True, value: float = 0.6) -> ScoredCase:
    metrics = [
        MetricValue(metric="factual_correctness", value=value, reason="ok"),
        MetricValue(metric="faithfulness", value=value),
        MetricValue(metric="context_precision", value=value),
        MetricValue(metric="context_recall", value=value),
    ]
    if not answerable:
        metrics = [
            MetricValue(metric="factual_correctness", value=value),
            MetricValue(metric="faithfulness", status="not_applicable"),
            MetricValue(metric="context_precision", status="not_applicable"),
            MetricValue(metric="context_recall", status="not_applicable"),
        ]
    return ScoredCase(
        case_id=case_id,
        record_status="completed",
        answerability="answerable" if answerable else "unanswerable",
        correct_refusal=True if not answerable else None,
        elapsed_seconds=60.0,
        metrics=metrics,
        gold_evidence_audit=[],
    )


def _cases() -> list[CollectedCase]:
    return [
        CollectedCase(
            case_id="Q0001",
            question_zh="q1",
            conversation_id="c1",
            turn_id="t1",
            attempt_id="a1",
            gateway_status="completed",
            record_status="completed",
            elapsed_seconds=60.0,
            retrieved_contexts=["a"],
        ),
        CollectedCase(
            case_id="Q0103",
            question_zh="q2",
            conversation_id="c2",
            turn_id="t2",
            attempt_id="a2",
            gateway_status="completed",
            record_status="completed",
            elapsed_seconds=45.0,
        ),
    ]


def test_summarize_cases_counts_and_latency() -> None:
    summary = summarize_cases(_cases())
    assert summary["total"] == 2
    assert summary["record_status"]["completed"] == 2
    assert summary["latency_seconds"]["p50"] == 52.5
    assert summary["latency_seconds"]["p95"] == 59.25


def test_macro_only_counts_numeric() -> None:
    scores = [_scored("Q0001", value=0.8), _scored("Q0103", answerable=False, value=0.9)]
    summary = summarize_scores(scores)
    fc = next(item for item in summary["metrics"] if item["metric"] == "factual_correctness")
    # both answerable and unanswerable get numeric FC
    assert fc["valid"] == 2
    assert fc["mean"] == pytest.approx(0.85)
    faith = next(item for item in summary["metrics"] if item["metric"] == "faithfulness")
    assert faith["valid"] == 1
    assert faith["not_applicable"] == 1


def test_unanswerable_retrieval_is_na_not_zero() -> None:
    scores = [_scored("Q0103", answerable=False)]
    summary = summarize_scores(scores)
    for row in summary["metrics"]:
        if row["metric"] in {"faithfulness", "context_precision", "context_recall"}:
            assert row["valid"] == 0
            assert row["not_applicable"] == 1
            assert row["mean"] is None


def test_stratify_groups_multi_evidence_types_without_double_counting_macro() -> None:
    from evaluation.dataset import GoldEvidenceAudit

    case = _scored("Q0085")
    case.gold_evidence_audit = [
        GoldEvidenceAudit(set_id="s1", paper_id="P01", evidence_type="text"),
        GoldEvidenceAudit(set_id="s1", paper_id="P08", evidence_type="figure"),
    ]
    stratified = stratify([case])
    # the case enters two evidence-type groups
    assert "text" in stratified["evidence_type"]
    assert "figure" in stratified["evidence_type"]
    # and two paper groups
    assert "P01" in stratified["paper"]
    assert "P08" in stratified["paper"]
    # and a cross-paper scope group (macro rows for the 4 metrics)
    assert len(stratified["scope"]["cross_paper"]) == 4
    # but the total-sample macro (answerability) only counts once
    assert len(stratified["answerability"]["answerable"]) == 4


def test_publish_report_is_atomic_and_readable(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = _manifest()
    cases = _cases()
    scores = [_scored("Q0001"), _scored("Q0103", answerable=False)]
    paths = publish_report(run_dir=run_dir, manifest=manifest, cases=cases, scores=scores)
    summary = json.loads(paths["summary"].read_text(encoding="utf-8"))
    assert summary["run_id"] == "run-test"
    assert summary["scores"]["answerable"] == 1
    assert summary["scores"]["unanswerable"] == 1
    markdown = paths["report"].read_text(encoding="utf-8")
    assert "factual_correctness" in markdown
    assert "context_recall" in markdown
    assert "correct refusal" in markdown.casefold()


def test_report_markdown_includes_judge_and_fingerprint() -> None:
    markdown = build_report_markdown(_manifest(), _cases(), [_scored("Q0001")])
    assert "ragas-0.4.3-collections.v2" in markdown
    assert "deepseek-v4-pro" in markdown
    assert "baseline" in markdown


def test_score_error_failure_types_tracked() -> None:
    case = _scored("Q0001")
    case.metrics[0].status = "score_error"
    case.metrics[0].error_code = "RuntimeError"
    summary = summarize_scores([case])
    assert summary["failure_types"]["RuntimeError"] == 1


def _scored_refusal(case_id: str, *, basis: str, correct_refusal: bool) -> ScoredCase:
    return ScoredCase(
        case_id=case_id,
        record_status="completed",
        answerability="unanswerable",
        correct_refusal=correct_refusal,
        refusal_basis=basis,
        elapsed_seconds=60.0,
        metrics=[MetricValue(metric="factual_correctness", value=0.6)],
        gold_evidence_audit=[],
    )


def test_refusal_breakdown_counts_four_bases() -> None:
    scores = [
        _scored_refusal("Q0001", basis="structural", correct_refusal=True),
        _scored_refusal("Q0002", basis="semantic", correct_refusal=True),
        _scored_refusal("Q0003", basis="none", correct_refusal=False),
        _scored_refusal("Q0004", basis="error", correct_refusal=False),
    ]
    summary = summarize_scores(scores)
    assert summary["correct_refusal"] == 2
    assert summary["wrong_refusal"] == 1  # error is not wrong refusal
    assert summary["refusal_structural"] == 1
    assert summary["refusal_semantic"] == 1
    assert summary["refusal_none"] == 1
    assert summary["refusal_error"] == 1
    assert summary["semantic_judge_calls"] == 3


def test_legacy_v1_record_without_basis_counts_as_none() -> None:
    legacy = ScoredCase(
        case_id="Q0103",
        record_status="completed",
        answerability="unanswerable",
        correct_refusal=False,
        elapsed_seconds=60.0,
        metrics=[MetricValue(metric="factual_correctness", value=0.6)],
        gold_evidence_audit=[],
    )
    summary = summarize_scores([legacy])
    assert summary["refusal_none"] == 1
    assert summary["wrong_refusal"] == 1
    assert summary["refusal_error"] == 0


def test_report_markdown_includes_refusal_breakdown() -> None:
    scores = [
        _scored_refusal("Q0001", basis="structural", correct_refusal=True),
        _scored_refusal("Q0002", basis="semantic", correct_refusal=True),
        _scored_refusal("Q0003", basis="none", correct_refusal=False),
    ]
    markdown = build_report_markdown(_manifest(), _cases(), scores)
    assert "## Refusal breakdown (unanswerable)" in markdown
    assert "Structural refusal: 1 / 3" in markdown
    assert "Semantic refusal: 1 / 3" in markdown
    assert "Not refused: 1 / 3" in markdown
    assert "Judge error (fell back to structural): 0" in markdown
    assert "Semantic judge calls: 2" in markdown

"""Atomic, append-friendly reporting and stratified diagnostics.

Publishes per-case JSONL plus ``summary.json`` and ``report.md`` using
temp-file + ``os.replace`` for atomic writes.  Resume ignores incomplete tail
records and never duplicates already-published cases/scores.
"""

from __future__ import annotations

import json
import os
import statistics
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .dataset import CollectedCase, RunManifest, ScoredCase

MACRO_METRICS = ("factual_correctness", "faithfulness", "context_precision", "context_recall")


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(content, encoding="utf-8")
    os.replace(temp, path)


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _percentiles(values: Sequence[float]) -> dict[str, float | None]:
    if not values:
        return {"p50": None, "p95": None}
    ordered = sorted(values)
    def percentile(q: float) -> float:
        index = (len(ordered) - 1) * q
        lower = int(index)
        upper = lower + 1 if lower + 1 < len(ordered) else lower
        return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)
    return {"p50": round(percentile(0.50), 3), "p95": round(percentile(0.95), 3)}


def _metric_macro(scores: Sequence[ScoredCase], metric: str) -> dict[str, Any]:
    numeric: list[float] = []
    n_applicable = 0
    not_applicable = 0
    score_error = 0
    for case in scores:
        found = next((item for item in case.metrics if item.metric == metric), None)
        if found is None:
            continue
        if found.is_numeric:
            numeric.append(float(found.value))
            n_applicable += 1
        elif found.status == "not_applicable":
            not_applicable += 1
        elif found.status == "score_error":
            score_error += 1
    return {
        "metric": metric,
        "valid": len(numeric),
        "mean": round(statistics.fmean(numeric), 4) if numeric else None,
        "p50": round(statistics.median(numeric), 4) if numeric else None,
        "not_applicable": not_applicable,
        "score_error": score_error,
    }


def summarize_cases(cases: Sequence[CollectedCase]) -> dict[str, Any]:
    counts: dict[str, int] = defaultdict(int)
    for case in cases:
        counts[case.record_status] += 1
    latencies = [float(case.elapsed_seconds) for case in cases if case.elapsed_seconds is not None]
    return {
        "total": len(cases),
        "record_status": dict(counts),
        "latency_seconds": _percentiles(latencies),
    }


def summarize_scores(scores: Sequence[ScoredCase]) -> dict[str, Any]:
    answerable = [case for case in scores if case.answerability == "answerable"]
    unanswerable = [case for case in scores if case.answerability == "unanswerable"]
    correct_refusals = sum(1 for case in unanswerable if case.correct_refusal)
    false_refusals = sum(1 for case in answerable if case.false_refusal)
    refusal_structural = 0
    refusal_semantic = 0
    refusal_none = 0
    refusal_error = 0
    for case in unanswerable:
        basis = case.refusal_basis
        if basis == "structural":
            refusal_structural += 1
        elif basis == "semantic":
            refusal_semantic += 1
        elif basis == "error":
            refusal_error += 1
        else:
            # None (legacy v1 records) and "none" both land here.
            refusal_none += 1
    semantic_judge_calls = refusal_semantic + refusal_none + refusal_error
    metric_rows = [_metric_macro(scores, metric) for metric in MACRO_METRICS]
    failure_types: dict[str, int] = defaultdict(int)
    for case in scores:
        for item in case.metrics:
            if item.status == "score_error":
                failure_types[item.error_code or "score_error"] += 1
        if case.record_status == "agent_failure":
            failure_types["agent_failure"] += 1
    return {
        "total": len(scores),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "correct_refusal": correct_refusals,
        "wrong_refusal": refusal_none,
        "false_refusal_in_answerable": false_refusals,
        "refusal_structural": refusal_structural,
        "refusal_semantic": refusal_semantic,
        "refusal_none": refusal_none,
        "refusal_error": refusal_error,
        "semantic_judge_calls": semantic_judge_calls,
        "metrics": metric_rows,
        "failure_types": dict(failure_types),
    }


def stratify(scores: Sequence[ScoredCase]) -> dict[str, Any]:
    """Stratified macro by answerability, scope, paper, and evidence type.

    A case with multiple evidence types may appear in several type groups, but
    the total-sample macro is only counted once per metric.
    """
    groups: dict[str, dict[str, list[ScoredCase]]] = {
        "answerability": {"answerable": [], "unanswerable": []},
        "scope": {"single_paper": [], "cross_paper": []},
        "paper": defaultdict(list),
        "evidence_type": defaultdict(list),
    }
    for case in scores:
        group = "answerable" if case.answerability == "answerable" else "unanswerable"
        groups["answerability"][group].append(case)
        paper_ids = {audit.paper_id for audit in case.gold_evidence_audit}
        scope = "single_paper" if len(paper_ids) <= 1 else "cross_paper"
        groups["scope"][scope].append(case)
    for case in scores:
        for audit in case.gold_evidence_audit:
            groups["paper"][audit.paper_id].append(case)
            groups["evidence_type"][audit.evidence_type or "unknown"].append(case)
    return {
        "answerability": {key: [_metric_macro(v, m) for m in MACRO_METRICS] for key, v in groups["answerability"].items()},
        "scope": {key: [_metric_macro(v, m) for m in MACRO_METRICS] for key, v in groups["scope"].items()},
        "paper": {key: [_metric_macro(v, m) for m in MACRO_METRICS] for key, v in groups["paper"].items()},
        "evidence_type": {key: [_metric_macro(v, m) for m in MACRO_METRICS] for key, v in groups["evidence_type"].items()},
    }


def _scores_by_case(scores: Sequence[ScoredCase]) -> dict[str, ScoredCase]:
    return {case.case_id: case for case in scores}


def build_summary(
    manifest: RunManifest,
    cases: Sequence[CollectedCase],
    scores: Sequence[ScoredCase],
) -> dict[str, Any]:
    return {
        "run_id": manifest.run_id,
        "protocol_version": manifest.protocol_version,
        "evaluation_protocol_version": manifest.evaluation_protocol_version,
        "dataset_sha256": manifest.dataset_sha256,
        "corpus_sha256": manifest.corpus_sha256,
        "git_revision": manifest.git_revision,
        "judge_profile": manifest.judge_profile,
        "cases": summarize_cases(cases),
        "scores": summarize_scores(scores),
        "stratified": stratify(scores),
    }


def build_report_markdown(
    manifest: RunManifest,
    cases: Sequence[CollectedCase],
    scores: Sequence[ScoredCase],
) -> str:
    summary = build_summary(manifest, cases, scores)
    lines: list[str] = []
    lines.append(f"# Ragas Evaluation Report — {manifest.run_id}")
    lines.append("")
    lines.append(f"- Protocol: {manifest.evaluation_protocol_version} ({manifest.protocol_version})")
    lines.append(f"- Git revision: {manifest.git_revision or 'unknown'}")
    lines.append(f"- Dataset SHA-256: {manifest.dataset_sha256}")
    lines.append(f"- Corpus SHA-256: {manifest.corpus_sha256}")
    lines.append(f"- Judge model: {manifest.judge_profile.get('model', 'unknown')} "
                 f"(tier {manifest.judge_profile.get('judge_tier', 'unknown')})")
    lines.append("")
    lines.append("## Case collection")
    case_stats = summary["cases"]
    lines.append("")
    lines.append(f"- Total: {case_stats['total']}")
    for status, count in sorted(case_stats["record_status"].items()):
        lines.append(f"- {status}: {count}")
    latency = case_stats["latency_seconds"]
    lines.append(f"- Latency P50: {latency['p50']}s, P95: {latency['p95']}s")
    lines.append("")
    lines.append("## Ragas metrics (macro)")
    lines.append("")
    lines.append("| Metric | valid | mean | P50 | N/A | score_error |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in summary["scores"]["metrics"]:
        lines.append(
            f"| {row['metric']} | {row['valid']} | {row['mean']} | {row['p50']} "
            f"| {row['not_applicable']} | {row['score_error']} |"
        )
    lines.append("")
    refusal = summary["scores"]
    lines.append(
        f"- Correct refusal (unanswerable): {refusal['correct_refusal']}/{refusal['unanswerable']}"
    )
    lines.append(f"- False refusal in answerable: {refusal['false_refusal_in_answerable']}")
    lines.append("")
    lines.append("## Refusal breakdown (unanswerable)")
    lines.append("")
    lines.append(
        f"- Structural refusal: {refusal['refusal_structural']} / "
        f"{refusal['unanswerable']}"
    )
    lines.append(
        f"- Semantic refusal: {refusal['refusal_semantic']} / "
        f"{refusal['unanswerable']}"
    )
    lines.append(
        f"- Not refused: {refusal['refusal_none']} / "
        f"{refusal['unanswerable']}"
    )
    lines.append(
        f"- Judge error (fell back to structural): {refusal['refusal_error']}"
    )
    lines.append(f"- Semantic judge calls: {refusal['semantic_judge_calls']}")
    lines.append("")
    lines.append("## Failure classification")
    for kind, count in sorted(summary["scores"]["failure_types"].items()):
        lines.append(f"- {kind}: {count}")
    lines.append("")
    lines.append("## Stratified macro")
    lines.append("")
    for group_name in ("answerability", "scope"):
        lines.append(f"### {group_name}")
        for label, rows in summary["stratified"][group_name].items():
            line = ", ".join(f"{row['metric']}={row['mean']}" for row in rows)
            lines.append(f"- {label}: {line}")
    return "\n".join(lines) + "\n"


def publish_report(
    *,
    run_dir: str | Path,
    manifest: RunManifest,
    cases: Sequence[CollectedCase],
    scores: Sequence[ScoredCase],
) -> dict[str, Path]:
    """Atomically write summary.json and report.md into the run directory."""
    run_dir = Path(run_dir)
    summary = build_summary(manifest, cases, scores)
    _atomic_write_json(run_dir / "summary.json", summary)
    report_path = run_dir / "report.md"
    _atomic_write(report_path, build_report_markdown(manifest, cases, scores))
    return {"summary": run_dir / "summary.json", "report": report_path}


__all__ = [
    "build_report_markdown",
    "build_summary",
    "publish_report",
    "stratify",
    "summarize_cases",
    "summarize_scores",
]

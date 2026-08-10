"""Ragas 0.4.3 scoring adapter for immutable collected cases.

Ragas is imported lazily inside the score path only.  Metrics are applied
individually against their own parameter contract; ``gold_evidence_contexts``,
Observation IDs, and locators never enter metric kwargs.  Unanswerable cases
get Factual Correctness against the fixed refusal reference; retrieval metrics
stay ``not_applicable``.

Score fill semantics: re-running ``score`` re-scores only records that are
missing, placeholder failures, or partially errored; valid records are
preserved, and the merged ``scores.jsonl`` is replaced atomically so stale
placeholder lines never double-count in reports.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .config import EvaluatorProfile, resolve_credential
from .dataset import (
    CollectedCase,
    EVALUATION_PROTOCOL_VERSION,
    GoldCase,
    MetricValue,
    ScoredCase,
    UNANSWERABLE_REFUSAL_REFERENCE,
    gold_evidence_audit,
)
from .evaluator_provider import build_judge_llm, model_fingerprint


class ScorerError(RuntimeError):
    pass


ANSWERABLE_METRICS = (
    "factual_correctness",
    "faithfulness",
    "context_precision",
    "context_recall",
)

PLACEHOLDER_RECORD_STATUSES = frozenset(
    {"agent_failure", "collection_error", "evidence_unavailable"}
)

_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0
_HEARTBEAT_INTERVAL_SECONDS = 30.0
_MIN_CASE_TIMEOUT_SECONDS = 600.0


def _load_cases(cases_path: Path) -> dict[str, CollectedCase]:
    records: dict[str, CollectedCase] = {}
    if not cases_path.is_file():
        return records
    for line in cases_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = CollectedCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            continue
        records[record.case_id] = record
    return records


def _load_gold(gold_path: Path) -> dict[str, GoldCase]:
    from .dataset import load_gold

    return {case.case_id: case for case in load_gold(gold_path)}


def _existing_scores(scores_path: Path) -> dict[str, ScoredCase]:
    records: dict[str, ScoredCase] = {}
    if not scores_path.is_file():
        return records
    for line in scores_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = ScoredCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError):
            continue
        records[record.case_id] = record
    return records


def _score_needs_refresh(existing: ScoredCase | None) -> bool:
    """True when a score record must be recomputed by the fill pass.

    Refreshed records are exactly the ones that do not represent a valid
    completed judgment: missing records, placeholder failure/evidence records,
    partially scored records, or records containing at least one ``score_error``
    metric.  Valid numeric/``not_applicable`` records are never re-scored, so
    re-running a run never re-pays for completed cases.
    """
    if existing is None:
        return True
    if existing.record_status in PLACEHOLDER_RECORD_STATUSES:
        return True
    if not existing.metrics or len(existing.metrics) < len(ANSWERABLE_METRICS):
        return True
    return any(item.status == "score_error" for item in existing.metrics)


class RagasScorer:
    """Applies the four Ragas 0.4.3 metrics per case.

    ``max_concurrency=None`` (the default) fans out to all pending cases at
    once; a positive integer caps the in-flight judge calls per run.
    """

    def __init__(
        self,
        profile: EvaluatorProfile,
        api_key: str,
        *,
        model: str | None = None,
        base_url: str | None = None,
        request_timeout_seconds: float | None = None,
        max_concurrency: int | None = None,
        provider_retries: int = 2,
        case_timeout_seconds: float | None = None,
        progress: bool = True,
    ):
        self.profile = profile
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self.request_timeout_seconds = request_timeout_seconds
        self.max_concurrency = max_concurrency
        self.provider_retries = provider_retries
        self.case_timeout_seconds = case_timeout_seconds
        self.progress = progress
        self._llm = None
        self._metrics: dict[str, Any] | None = None

    def _log(self, message: str) -> None:
        if self.progress:
            print(f"[score] {message}", file=sys.stderr, flush=True)

    def _effective_case_timeout(self) -> float:
        if self.case_timeout_seconds is not None:
            return self.case_timeout_seconds
        request_timeout = self.request_timeout_seconds or 120.0
        worst_legitimate = request_timeout * (self.provider_retries + 1) * len(ANSWERABLE_METRICS)
        return max(_MIN_CASE_TIMEOUT_SECONDS, worst_legitimate + 300.0)

    def _get_metrics(self) -> dict[str, Any]:
        if self._metrics is None:
            from ragas.metrics.collections import (
                ContextPrecision,
                ContextRecall,
                FactualCorrectness,
                Faithfulness,
            )

            llm = build_judge_llm(
                self.profile,
                self.api_key,
                model=self.model,
                base_url=self.base_url,
                request_timeout_seconds=self.request_timeout_seconds,
            )
            self._llm = llm
            self._metrics = {
                "factual_correctness": FactualCorrectness(llm=llm, mode="f1"),
                "faithfulness": Faithfulness(llm=llm),
                "context_precision": ContextPrecision(llm=llm),
                "context_recall": ContextRecall(llm=llm),
            }
        return self._metrics

    async def _call_metric(
        self,
        metric: Any,
        *,
        case_id: str | None = None,
        **kwargs: Any,
    ) -> MetricValue:
        retries = 0
        while True:
            try:
                result = await metric.ascore(**kwargs)
                value = float(result.value)
                if not (0.0 <= value <= 1.0):
                    return MetricValue(
                        metric=metric.name,
                        status="score_error",
                        error_code="invalid_value",
                        error_message=f"Metric returned non-[0,1] value: {value!r}",
                        retries=retries,
                    )
                return MetricValue(
                    metric=metric.name,
                    value=value,
                    reason=str(result.reason) if getattr(result, "reason", None) else None,
                    traces=getattr(result, "traces", None),
                    retries=retries,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                retries += 1
                if retries <= self.provider_retries:
                    delay = min(
                        _RETRY_BASE_DELAY_SECONDS * (2 ** (retries - 1)),
                        _RETRY_MAX_DELAY_SECONDS,
                    )
                    delay = random.uniform(0.0, delay)
                    self._log(
                        f"metric retry case={case_id} metric={metric.name} "
                        f"attempt={retries}/{self.provider_retries + 1} "
                        f"delay={delay:.1f}s error={type(exc).__name__}: {str(exc)[:300]}"
                    )
                    await asyncio.sleep(delay)
                    continue
                self._log(
                    f"metric failed case={case_id} metric={metric.name} "
                    f"attempts={retries} error={type(exc).__name__}: {str(exc)[:300]}"
                )
                return MetricValue(
                    metric=metric.name,
                    status="score_error",
                    error_code=type(exc).__name__,
                    error_message=str(exc)[:1000],
                    retries=retries,
                )

    async def _judge_answerable_refusal(
        self,
        *,
        question: str,
        response: str,
        reference: str,
        structural_refusal: bool,
    ) -> tuple[bool, str | None, Any | None, str | None]:
        """Pure semantic false-refusal check for answerable responses."""
        if structural_refusal:
            return True, "structural", None, None
        if not response.strip():
            return False, "none", None, None
        from .refusal_judge import (
            judge_answerable_refusal,
            semantic_refusal_holds,
        )

        try:
            verdict = await judge_answerable_refusal(
                self._llm,
                question=question,
                response=response,
                reference=reference,
                provider_retries=self.provider_retries,
            )
        except Exception as exc:
            return False, "error", None, f"{type(exc).__name__}: {exc}"[:1000]
        holds = semantic_refusal_holds(verdict)
        return holds, "semantic" if holds else "none", verdict, None

    async def score_one(self, collected: CollectedCase, gold: GoldCase) -> ScoredCase:
        metrics = self._get_metrics()
        audit = gold_evidence_audit(gold)
        locator_total = len(collected.citations)
        locator_hits = sum(1 for citation in collected.citations if citation.physical_page is not None)

        values: list[MetricValue] = []
        if collected.record_status != "completed":
            for metric_name in ANSWERABLE_METRICS:
                values.append(
                    MetricValue(
                        metric=metric_name,
                        status="agent_failure"
                        if collected.record_status == "agent_failure"
                        else "evidence_unavailable",
                    )
                )
            return ScoredCase(
                case_id=collected.case_id,
                record_status=collected.record_status,
                answerability=gold.answerability,
                citation_locator_hits=locator_hits,
                citation_locator_total=locator_total,
                elapsed_seconds=collected.elapsed_seconds,
                metrics=values,
                gold_evidence_audit=audit,
            )

        user_input = collected.question_zh
        response = collected.assistant_content or ""
        if not gold.answerable:
            reference = UNANSWERABLE_REFUSAL_REFERENCE
            values.append(
                await self._call_metric(
                    metrics["factual_correctness"],
                    case_id=collected.case_id,
                    response=response,
                    reference=reference,
                )
            )
            for metric_name in ("faithfulness", "context_precision", "context_recall"):
                values.append(MetricValue(metric=metric_name, status="not_applicable"))
            structural_refusal = _structural_refusal(collected)
            refusal_detected = structural_refusal
            correct_refusal = structural_refusal
            refusal_basis = "structural" if structural_refusal else None
            refusal_verdict = None
            refusal_judge_error = None
            if not structural_refusal and collected.outcome == "answered":
                from .refusal_judge import (
                    judge_semantic_refusal,
                    unanswerable_refusal_holds,
                )

                try:
                    verdict = await judge_semantic_refusal(
                        self._llm,
                        question=user_input,
                        response=response,
                        reference=reference,
                        provider_retries=self.provider_retries,
                    )
                except Exception as exc:
                    # Judge failure never silently passes or fails the case:
                    # record the error and fall back to the (false) structural
                    # signal; the report shows the error count separately.
                    refusal_basis = "error"
                    refusal_judge_error = f"{type(exc).__name__}: {exc}"[:1000]
                else:
                    refusal_verdict = verdict
                    if unanswerable_refusal_holds(verdict):
                        correct_refusal = True
                        refusal_detected = True
                        refusal_basis = "semantic"
                    else:
                        refusal_basis = "none"
            return ScoredCase(
                case_id=collected.case_id,
                record_status=collected.record_status,
                answerability=gold.answerability,
                correct_refusal=correct_refusal,
                refusal_detected=refusal_detected,
                refusal_basis=refusal_basis,
                refusal_verdict=refusal_verdict,
                refusal_judge_error=refusal_judge_error,
                citation_locator_hits=locator_hits,
                citation_locator_total=locator_total,
                elapsed_seconds=collected.elapsed_seconds,
                metrics=values,
                gold_evidence_audit=audit,
            )

        reference = gold.reference_answer_zh or ""
        retrieved_contexts = collected.retrieved_contexts
        if not retrieved_contexts:
            for metric_name in ANSWERABLE_METRICS:
                values.append(MetricValue(metric=metric_name, status="evidence_unavailable"))
            false_refusal, refusal_basis, refusal_verdict, refusal_judge_error = (
                await self._judge_answerable_refusal(
                    question=user_input,
                    response=response,
                    reference=reference,
                    structural_refusal=_structural_refusal(collected),
                )
            )
            return ScoredCase(
                case_id=collected.case_id,
                record_status="evidence_unavailable",
                answerability=gold.answerability,
                false_refusal=false_refusal,
                refusal_basis=refusal_basis,
                refusal_verdict=refusal_verdict,
                refusal_judge_error=refusal_judge_error,
                citation_locator_hits=locator_hits,
                citation_locator_total=locator_total,
                elapsed_seconds=collected.elapsed_seconds,
                metrics=values,
                gold_evidence_audit=audit,
            )

        values.append(
            await self._call_metric(
                metrics["factual_correctness"],
                case_id=collected.case_id,
                response=response,
                reference=reference,
            )
        )
        values.append(
            await self._call_metric(
                metrics["faithfulness"],
                case_id=collected.case_id,
                user_input=user_input,
                response=response,
                retrieved_contexts=retrieved_contexts,
            )
        )
        values.append(
            await self._call_metric(
                metrics["context_precision"],
                case_id=collected.case_id,
                user_input=user_input,
                reference=reference,
                retrieved_contexts=retrieved_contexts,
            )
        )
        values.append(
            await self._call_metric(
                metrics["context_recall"],
                case_id=collected.case_id,
                user_input=user_input,
                reference=reference,
                retrieved_contexts=retrieved_contexts,
            )
        )
        false_refusal, refusal_basis, refusal_verdict, refusal_judge_error = (
            await self._judge_answerable_refusal(
                question=user_input,
                response=response,
                reference=reference,
                structural_refusal=_structural_refusal(collected),
            )
        )
        return ScoredCase(
            case_id=collected.case_id,
            record_status=collected.record_status,
            answerability=gold.answerability,
            false_refusal=false_refusal,
            refusal_basis=refusal_basis,
            refusal_verdict=refusal_verdict,
            refusal_judge_error=refusal_judge_error,
            citation_locator_hits=locator_hits,
            citation_locator_total=locator_total,
            elapsed_seconds=collected.elapsed_seconds,
            metrics=values,
            gold_evidence_audit=audit,
        )

    async def score_all(self, collected_cases: Sequence[CollectedCase], gold_cases: Mapping[str, GoldCase]) -> list[ScoredCase]:
        gold_map = dict(gold_cases)
        results: list[ScoredCase] = []
        total = len(collected_cases)
        started = time.monotonic()
        done = 0
        in_flight = 0
        score_errors = 0
        self._log(
            f"score_all start cases={total} "
            f"max_concurrency={self.max_concurrency or total} "
            f"provider_retries={self.provider_retries} "
            f"request_timeout={self.request_timeout_seconds or 'default'}"
        )

        async def _heartbeat() -> None:
            while True:
                await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
                self._log(
                    f"progress completed={done}/{total} in_flight={in_flight} "
                    f"score_errors={score_errors} "
                    f"elapsed={time.monotonic() - started:.0f}s"
                )

        async def run_one(collected: CollectedCase) -> ScoredCase:
            gold = gold_map.get(collected.case_id)
            if gold is None:
                return ScoredCase(
                    case_id=collected.case_id,
                    record_status=collected.record_status,
                    metrics=[
                        MetricValue(
                            metric=name,
                            status="score_error",
                            error_code="missing_gold",
                            error_message="No gold entry for this case.",
                        )
                        for name in ANSWERABLE_METRICS
                    ],
                )
            return await self.score_one(collected, gold)

        async def guarded(collected: CollectedCase) -> ScoredCase:
            nonlocal done, in_flight, score_errors
            in_flight += 1
            case_started = time.monotonic()
            timeout = self._effective_case_timeout()
            try:
                result = await asyncio.wait_for(run_one(collected), timeout=timeout)
            except asyncio.TimeoutError:
                self._log(
                    f"case timeout case={collected.case_id} "
                    f"elapsed={time.monotonic() - case_started:.0f}s"
                )
                result = ScoredCase(
                    case_id=collected.case_id,
                    record_status=collected.record_status,
                    metrics=[
                        MetricValue(
                            metric=name,
                            status="score_error",
                            error_code="case_timeout",
                            error_message=(
                                f"Scoring timed out after {timeout:.0f}s."
                            ),
                        )
                        for name in ANSWERABLE_METRICS
                    ],
                )
            except Exception as exc:
                self._log(
                    f"case failed case={collected.case_id} "
                    f"error={type(exc).__name__}: {str(exc)[:300]}"
                )
                result = ScoredCase(
                    case_id=collected.case_id,
                    record_status=collected.record_status,
                    metrics=[
                        MetricValue(
                            metric=name,
                            status="score_error",
                            error_code=type(exc).__name__,
                            error_message=str(exc)[:1000],
                        )
                        for name in ANSWERABLE_METRICS
                    ],
                )
            finally:
                in_flight -= 1
                done += 1
                metric_errors = sum(
                    1 for item in result.metrics if item.status == "score_error"
                )
                if metric_errors:
                    score_errors += 1
                self._log(
                    f"case done case={collected.case_id} "
                    f"status={result.record_status} metric_errors={metric_errors} "
                    f"elapsed={time.monotonic() - case_started:.0f}s"
                )
            return result

        semaphore = (
            asyncio.Semaphore(self.max_concurrency)
            if self.max_concurrency
            else None
        )

        async def throttled(collected: CollectedCase) -> ScoredCase:
            if semaphore is not None:
                async with semaphore:
                    return await guarded(collected)
            return await guarded(collected)

        heartbeat = asyncio.create_task(_heartbeat())
        try:
            batch_size = self.max_concurrency or total or 1
            for batch in _batched(collected_cases, batch_size):
                results.extend(
                    await asyncio.gather(*(throttled(item) for item in batch))
                )
        finally:
            heartbeat.cancel()
        self._log(
            f"score_all done cases={done}/{total} score_errors={score_errors} "
            f"elapsed={time.monotonic() - started:.0f}s"
        )
        return results


def _structural_refusal(collected: CollectedCase) -> bool:
    """Existing structural refusal signal: the formal insufficient path."""
    return bool(
        collected.outcome in {"insufficient_evidence", None}
        or (collected.research_status == "insufficient")
    )


def _batched(values: Sequence[Any], size: int) -> list[list[Any]]:
    return [list(values[index : index + size]) for index in range(0, len(values), size)]


def score_run(
    *,
    run_dir: str | Path,
    gold_path: str | Path,
    profile: EvaluatorProfile,
    env_file: str | Path | None = None,
    model: str | None = None,
    base_url: str | None = None,
    request_timeout_seconds: float | None = None,
    max_concurrency: int | None = None,
    provider_retries: int = 2,
    only_case: str | None = None,
    overwrite: bool = False,
) -> tuple[list[ScoredCase], dict[str, int], str]:
    """Score all immutable collected cases and publish merged score records.

    Returns ``(scored_cases, status_counts, fingerprint)``.  Does not launch the
    Agent, does not read gold into the collect path, and never overwrites the
    original cases.jsonl.  With ``overwrite=True`` the selected cases are all
    re-scored (existing scores included).  Without ``overwrite`` the fill pass
    re-scores only records that are missing, placeholder failures, or partially
    errored (see ``_score_needs_refresh``); valid existing scores are preserved.
    Whenever the file is replaced, the previous ``scores.jsonl`` is backed up to
    ``scores.legacy.jsonl`` first and the merged file is written atomically, so
    a filled run never leaves duplicate or stale records in reports.
    """
    run_dir = Path(run_dir)
    cases = _load_cases(run_dir / "cases.jsonl")
    gold = _load_gold(Path(gold_path))
    if only_case:
        cases = {key: value for key, value in cases.items() if key == only_case}
    if not cases:
        raise ScorerError("No completed cases to score.")

    api_key = resolve_credential(profile, env_file=env_file)
    scorer = RagasScorer(
        profile,
        api_key,
        model=model,
        base_url=base_url,
        request_timeout_seconds=request_timeout_seconds,
        max_concurrency=max_concurrency,
        provider_retries=provider_retries,
    )
    scores_path = run_dir / "scores.jsonl"
    existing = _existing_scores(scores_path)
    if overwrite:
        selected_ids = set(cases)
        to_score = list(cases.values())
        preserved = {
            case_id: case
            for case_id, case in existing.items()
            if case_id not in selected_ids
        }
    else:
        to_score = [
            case
            for case in cases.values()
            if _score_needs_refresh(existing.get(case.case_id))
        ]
        preserved = {}
    start = time.monotonic()
    if to_score:
        results = asyncio.run(scorer.score_all(to_score, gold))
    else:
        results = []
    elapsed = time.monotonic() - start
    combined_map = {
        **existing,
        **preserved,
        **{case.case_id: case for case in results},
    }
    combined = [combined_map[case_id] for case_id in sorted(combined_map)]
    if results:
        # Merged write: replace the file atomically so stale placeholder or
        # partial records never double-count in later reports.  Back up first.
        if scores_path.is_file():
            backup_path = run_dir / "scores.legacy.jsonl"
            backup_path.write_text(
                scores_path.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        scores_path.parent.mkdir(parents=True, exist_ok=True)
        temp = scores_path.with_name(scores_path.name + ".tmp")
        with temp.open("w", encoding="utf-8") as stream:
            for case in combined:
                stream.write(case.model_dump_json() + "\n")
        os.replace(temp, scores_path)
    counts: dict[str, int] = {}
    for case in combined:
        counts[case.record_status] = counts.get(case.record_status, 0) + 1
    counts["score_elapsed_seconds"] = int(elapsed)
    fingerprint = model_fingerprint(profile, model=model)
    fingerprint["score_protocol_version"] = EVALUATION_PROTOCOL_VERSION
    return combined, counts, json.dumps(fingerprint, sort_keys=True)


__all__ = [
    "ANSWERABLE_METRICS",
    "RagasScorer",
    "ScorerError",
    "score_run",
]

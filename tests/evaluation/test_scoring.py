"""Contract tests for Ragas metric mapping, N/A rules, errors, and retries."""

from __future__ import annotations

import asyncio
from pathlib import Path


from evaluation.dataset import (
    CollectedCase,
    GoldCase,
    UNANSWERABLE_REFUSAL_REFERENCE,
)
from evaluation.scorer import (
    ANSWERABLE_METRICS,
    RagasScorer,
    _existing_scores,
    _load_cases,
)


class CapturedMetric:
    """Fake metric that records kwargs and returns a scripted result."""

    def __init__(self, name: str, value=0.7, error: Exception | None = None):
        self.name = name
        self.value = value
        self.error = error
        self.failures_left = 1 if error is not None else 0
        self.calls: list[dict] = []

    async def ascore(self, **kwargs):
        self.calls.append(kwargs)
        if self.failures_left > 0:
            self.failures_left -= 1
            raise self.error
        return _MetricResult(self.value)


class _MetricResult:
    def __init__(self, value):
        self.value = value
        self.reason = "ok"
        self.traces = None


def _scorer_with_fake_metrics(metrics: dict[str, CapturedMetric]) -> RagasScorer:
    from evaluation.config import EvaluatorProfile

    profile = EvaluatorProfile(
        provider_id="fake",
        base_url="http://127.0.0.1",
        model="fake",
        credential_env="FAKE_KEY",
        wire_api="chat_completions",
    )
    scorer = RagasScorer(profile, "key")
    scorer._metrics = metrics
    return scorer


def _completed_case(case_id: str = "Q0001") -> CollectedCase:
    return CollectedCase(
        case_id=case_id,
        question_zh="问题",
        conversation_id="c",
        turn_id="t",
        attempt_id="a",
        gateway_status="completed",
        outcome="answered",
        research_status="complete",
        assistant_content="回答",
        record_status="completed",
        retrieved_contexts=["ctx1", "ctx2"],
        retrieved_context_ids=["obs_1", "obs_2"],
    )


def _gold(case_id: str = "Q0001", answerable: bool = True) -> GoldCase:
    return GoldCase(
        case_id=case_id,
        answerability="answerable" if answerable else "unanswerable",
        reference_answer_zh="参考答案" if answerable else UNANSWERABLE_REFUSAL_REFERENCE,
    )


def test_answerable_metric_kwargs_whitelist() -> None:
    metrics = {
        "factual_correctness": CapturedMetric("factual_correctness"),
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }
    scorer = _scorer_with_fake_metrics(metrics)
    case = _completed_case()
    result = asyncio.run(scorer.score_one(case, _gold()))
    assert result.record_status == "completed"
    assert set(metrics["factual_correctness"].calls[0]) == {"response", "reference"}
    assert set(metrics["faithfulness"].calls[0]) == {"user_input", "response", "retrieved_contexts"}
    assert set(metrics["context_precision"].calls[0]) == {"user_input", "reference", "retrieved_contexts"}
    assert set(metrics["context_recall"].calls[0]) == {"user_input", "reference", "retrieved_contexts"}
    # gold evidence / observation ids / locators never enter metric kwargs
    all_keys = set()
    for metric in metrics.values():
        for call in metric.calls:
            all_keys.update(call)
    assert "gold_evidence_contexts" not in all_keys
    assert "observation_id" not in all_keys
    assert "locator" not in all_keys


def test_unanswerable_uses_refusal_and_retrieval_na() -> None:
    metrics = {
        "factual_correctness": CapturedMetric("factual_correctness"),
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }
    scorer = _scorer_with_fake_metrics(metrics)
    case = _completed_case("Q0103")
    case.outcome = "insufficient_evidence"
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    fc = next(item for item in result.metrics if item.metric == "factual_correctness")
    assert fc.is_numeric
    assert metrics["factual_correctness"].calls[0]["reference"] == UNANSWERABLE_REFUSAL_REFERENCE
    for name in ("faithfulness", "context_precision", "context_recall"):
        item = next(item for item in result.metrics if item.metric == name)
        assert item.status == "not_applicable"
        assert item.value is None


def test_numeric_value_range_is_validated() -> None:
    metrics = {
        "factual_correctness": CapturedMetric("factual_correctness", value=7.0),
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }
    scorer = _scorer_with_fake_metrics(metrics)
    result = asyncio.run(scorer.score_one(_completed_case(), _gold()))
    fc = next(item for item in result.metrics if item.metric == "factual_correctness")
    assert fc.status == "score_error"
    assert fc.error_code == "invalid_value"


def test_metric_error_records_score_error() -> None:
    metrics = {
        "factual_correctness": CapturedMetric("factual_correctness", error=RuntimeError("provider down")),
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }
    scorer = _scorer_with_fake_metrics(metrics)
    scorer.provider_retries = 0
    result = asyncio.run(scorer.score_one(_completed_case(), _gold()))
    fc = next(item for item in result.metrics if item.metric == "factual_correctness")
    assert fc.status == "score_error"
    assert fc.error_code == "RuntimeError"
    assert fc.retries == 1


def test_metric_error_retries_then_succeeds() -> None:
    metric = CapturedMetric("factual_correctness", error=RuntimeError("transient"))
    metrics = {
        "factual_correctness": metric,
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }
    scorer = _scorer_with_fake_metrics(metrics)
    scorer.provider_retries = 1
    result = asyncio.run(scorer.score_one(_completed_case(), _gold()))
    fc = next(item for item in result.metrics if item.metric == "factual_correctness")
    assert fc.is_numeric
    assert fc.retries == 1


def test_missing_gold_records_score_error() -> None:
    metrics = {name: CapturedMetric(name) for name in ANSWERABLE_METRICS}
    scorer = _scorer_with_fake_metrics(metrics)
    cases = [_completed_case("Q9999")]
    gold_map = {"Q0001": _gold("Q0001")}
    results = asyncio.run(scorer.score_all(cases, gold_map))
    assert len(results) == 1
    assert all(item.status == "score_error" and item.error_code == "missing_gold" for item in results[0].metrics)


def test_agent_failure_does_not_call_metrics() -> None:
    metrics = {name: CapturedMetric(name) for name in ANSWERABLE_METRICS}
    scorer = _scorer_with_fake_metrics(metrics)
    case = _completed_case()
    case.record_status = "agent_failure"
    result = asyncio.run(scorer.score_one(case, _gold()))
    assert all(item.status == "agent_failure" for item in result.metrics)
    assert all(len(metric.calls) == 0 for metric in metrics.values())


def test_evidence_unavailable_does_not_convert_to_zero() -> None:
    metrics = {name: CapturedMetric(name) for name in ANSWERABLE_METRICS}
    scorer = _scorer_with_fake_metrics(metrics)
    case = _completed_case()
    case.retrieved_contexts = []
    result = asyncio.run(scorer.score_one(case, _gold()))
    assert all(item.status == "evidence_unavailable" and item.value is None for item in result.metrics)
    assert all(len(metric.calls) == 0 for metric in metrics.values())


def test_scores_jsonl_append_only_and_resume(sample_run_dir: Path) -> None:
    # score_run requires ragas at import time, so we test the reader helpers
    # plus a score-only resume against existing scores.jsonl directly.
    import json

    scores_path = sample_run_dir / "scores.jsonl"
    scores_path.write_text(
        json.dumps({"case_id": "Q0001", "record_status": "completed", "answerability": "answerable", "metrics": []})
        + "\n",
        encoding="utf-8",
    )
    existing = _existing_scores(scores_path)
    assert set(existing) == {"Q0001"}
    cases = _load_cases(sample_run_dir / "cases.jsonl")
    assert set(cases) == {"Q0001", "Q0103"}


def test_score_only_rerun_uses_existing_collection(monkeypatch, sample_run_dir: Path, tmp_path: Path) -> None:
    """Score-only re-run consumes immutable cases.jsonl and never talks to a Gateway."""
    import json

    from evaluation.config import EvaluatorProfile
    from evaluation.scorer import score_run

    profile = EvaluatorProfile(
        provider_id="fake",
        base_url="http://127.0.0.1",
        model="fake",
        credential_env="FAKE_EVAL_KEY",
        wire_api="chat_completions",
    )

    calls: dict[str, list] = {"score_all": []}

    class FakeRagasScorer:
        def __init__(self, *args, **kwargs):
            pass

        async def score_all(self, collected_cases, gold_cases):
            calls["score_all"].append((len(collected_cases), len(gold_cases)))
            results = []
            for collected in collected_cases:
                gold = gold_cases.get(collected.case_id)
                if gold is None:
                    continue
                from evaluation.dataset import MetricValue

                results.append(
                    __import__("evaluation.dataset", fromlist=["ScoredCase"]).ScoredCase(
                        case_id=collected.case_id,
                        record_status=collected.record_status,
                        answerability=gold.answerability,
                        metrics=[
                            MetricValue(metric="factual_correctness", value=0.7, reason="ok"),
                            MetricValue(metric="faithfulness", value=0.6, reason="ok"),
                            MetricValue(metric="context_precision", value=0.5, reason="ok"),
                            MetricValue(metric="context_recall", value=0.4, reason="ok"),
                        ],
                    )
                )
            return results

    monkeypatch.setenv("FAKE_EVAL_KEY", "test-key")
    monkeypatch.setattr("evaluation.scorer.RagasScorer", FakeRagasScorer)

    gold_path = tmp_path / "gold.json"
    gold_path.write_text(json.dumps(
        {
            "test_cases": [
                {"id": "Q0001", "gold": {"answerability": "answerable", "reference_answer_zh": "r", "claims": [], "evidence_sets": []}},
                {"id": "Q0103", "gold": {"answerability": "unanswerable", "reference_answer_zh": "r"}},
            ]
        },
        ensure_ascii=False,
    ), encoding="utf-8")

    scored, counts, fingerprint = score_run(
        run_dir=sample_run_dir,
        gold_path=gold_path,
        profile=profile,
        env_file=None,
    )
    assert calls["score_all"][0][0] == 2  # both cases scored once
    assert (sample_run_dir / "scores.jsonl").is_file()
    lines = (sample_run_dir / "scores.jsonl").read_text(encoding="utf-8").splitlines()
    assert len([line for line in lines if line.strip()]) == 2
    assert "ragas-0.4.3-collections" in fingerprint

    # Second run: existing scores are skipped, no new append.
    before = (sample_run_dir / "scores.jsonl").read_text(encoding="utf-8")
    scored2, counts2, _ = score_run(
        run_dir=sample_run_dir,
        gold_path=gold_path,
        profile=profile,
        env_file=None,
    )
    assert (sample_run_dir / "scores.jsonl").read_text(encoding="utf-8") == before
    assert len(scored2) == 2


def test_score_run_overwrite_rescores_selected_and_backs_up(
    monkeypatch, sample_run_dir: Path, tmp_path: Path
) -> None:
    """overwrite=True re-scores selected cases, preserves unselected, backs up legacy."""
    import json

    from evaluation.config import EvaluatorProfile
    from evaluation.scorer import score_run

    profile = EvaluatorProfile(
        provider_id="fake",
        base_url="http://127.0.0.1",
        model="fake",
        credential_env="FAKE_EVAL_KEY",
        wire_api="chat_completions",
    )

    class FakeRagasScorer:
        def __init__(self, *args, **kwargs):
            pass

        async def score_all(self, collected_cases, gold_cases):
            results = []
            for collected in collected_cases:
                gold = gold_cases.get(collected.case_id)
                if gold is None:
                    continue
                from evaluation.dataset import MetricValue

                kwargs = {
                    "case_id": collected.case_id,
                    "record_status": collected.record_status,
                    "answerability": gold.answerability,
                    "metrics": [MetricValue(metric="factual_correctness", value=0.9, reason="ok")],
                }
                if not gold.answerable:
                    kwargs["refusal_basis"] = "structural"
                    kwargs["correct_refusal"] = True
                results.append(
                    __import__("evaluation.dataset", fromlist=["ScoredCase"]).ScoredCase(**kwargs)
                )
            return results

    monkeypatch.setenv("FAKE_EVAL_KEY", "test-key")
    monkeypatch.setattr("evaluation.scorer.RagasScorer", FakeRagasScorer)

    gold_path = tmp_path / "gold.json"
    gold_path.write_text(json.dumps(
        {
            "test_cases": [
                {"id": "Q0001", "gold": {"answerability": "answerable", "reference_answer_zh": "r", "claims": [], "evidence_sets": []}},
                {"id": "Q0103", "gold": {"answerability": "unanswerable", "reference_answer_zh": "r"}},
            ]
        },
        ensure_ascii=False,
    ), encoding="utf-8")

    # First pass scores both cases.
    score_run(run_dir=sample_run_dir, gold_path=gold_path, profile=profile, env_file=None)
    first_lines = [
        line for line in (sample_run_dir / "scores.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(first_lines) == 2

    # Second pass overwrites only Q0103; Q0001's existing score must be preserved.
    score_run(
        run_dir=sample_run_dir,
        gold_path=gold_path,
        profile=profile,
        env_file=None,
        only_case="Q0103",
        overwrite=True,
    )
    assert (sample_run_dir / "scores.legacy.jsonl").is_file()
    assert (sample_run_dir / "scores.legacy.jsonl").read_text(encoding="utf-8") == "\n".join(first_lines) + "\n"
    records = {
        json.loads(line)["case_id"]: json.loads(line)
        for line in (sample_run_dir / "scores.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert set(records) == {"Q0001", "Q0103"}
    assert records["Q0001"]["refusal_basis"] is None  # preserved, not re-scored
    assert records["Q0103"]["refusal_basis"] == "structural"  # re-scored with the new field
    assert not (sample_run_dir / "scores.jsonl.tmp").exists()  # atomic replace left no temp file

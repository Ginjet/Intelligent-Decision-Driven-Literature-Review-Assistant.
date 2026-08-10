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


class FakeJudgeLLM:
    """Scripted structured-output LLM for the semantic refusal judge."""

    def __init__(self, verdict=None, error: Exception | None = None):
        self.verdict = verdict
        self.error = error
        self.calls = 0
        self.prompts: list[str] = []

    async def agenerate(self, prompt: str, response_model: type):
        self.calls += 1
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return self.verdict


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


def _scorer_with_fake_judge(
    metrics: dict[str, CapturedMetric],
    verdict=None,
    error: Exception | None = None,
) -> tuple[RagasScorer, FakeJudgeLLM]:
    scorer = _scorer_with_fake_metrics(metrics)
    judge = FakeJudgeLLM(verdict=verdict, error=error)
    scorer._llm = judge
    return scorer, judge


def _unanswerable_case(
    case_id: str = "Q0103",
    *,
    outcome: str = "answered",
    response: str = "不必然，缺乏证据支持。",
) -> CollectedCase:
    case = _completed_case(case_id)
    case.outcome = outcome
    case.assistant_content = response
    case.retrieved_contexts = []
    return case


def _semantic_verdict(*, refused: bool, asserts: bool):
    from evaluation.dataset import SemanticRefusalVerdict

    return SemanticRefusalVerdict(
        refused_semantically=refused,
        asserts_definite_conclusion=asserts,
        reason="fixture",
    )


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
    scorer, _ = _scorer_with_fake_judge(
        metrics,
        verdict=_semantic_verdict(refused=False, asserts=False),
    )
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


def test_score_needs_refresh_predicate() -> None:
    from evaluation.dataset import MetricValue, ScoredCase
    from evaluation.scorer import ANSWERABLE_METRICS, _score_needs_refresh

    def record(*, status: str = "completed", errored: bool = False) -> ScoredCase:
        metrics = []
        for name in ANSWERABLE_METRICS:
            if errored:
                metrics.append(
                    MetricValue(metric=name, status="score_error", error_code="boom")
                )
            elif name == "factual_correctness":
                metrics.append(MetricValue(metric=name, value=0.5, reason="ok"))
            else:
                metrics.append(MetricValue(metric=name, status="not_applicable"))
        return ScoredCase(
            case_id="Q0001",
            record_status=status,
            answerability="answerable",
            metrics=metrics,
        )

    assert _score_needs_refresh(None) is True
    assert _score_needs_refresh(record(status="agent_failure")) is True
    assert _score_needs_refresh(record(status="collection_error")) is True
    assert _score_needs_refresh(record(status="evidence_unavailable")) is True
    assert _score_needs_refresh(record(errored=True)) is True
    partial = record()
    partial.metrics = partial.metrics[:2]
    assert _score_needs_refresh(partial) is True
    assert _score_needs_refresh(record()) is False


def test_score_fill_rescores_placeholders_and_preserves_valid(
    monkeypatch, sample_run_dir: Path, tmp_path: Path
) -> None:
    """Non-overwrite fill re-scores only stale records and merges atomically."""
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

    scored_calls: list[list[str]] = []

    class FakeRagasScorer:
        def __init__(self, *args, **kwargs):
            pass

        async def score_all(self, collected_cases, gold_cases):
            scored_calls.append([c.case_id for c in collected_cases])
            results = []
            for collected in collected_cases:
                gold = gold_cases.get(collected.case_id)
                if gold is None:
                    continue
                from evaluation.dataset import MetricValue

                kwargs = {
                    "case_id": collected.case_id,
                    "record_status": "completed",
                    "answerability": gold.answerability,
                    "metrics": [
                        MetricValue(metric="factual_correctness", value=0.8, reason="ok"),
                        MetricValue(metric="faithfulness", value=0.7, reason="ok"),
                        MetricValue(metric="context_precision", value=0.6, reason="ok"),
                        MetricValue(metric="context_recall", value=0.5, reason="ok"),
                    ],
                }
                if not gold.answerable:
                    kwargs["refusal_basis"] = "structural"
                    kwargs["correct_refusal"] = True
                results.append(
                    __import__(
                        "evaluation.dataset", fromlist=["ScoredCase"]
                    ).ScoredCase(**kwargs)
                )
            return results

    monkeypatch.setenv("FAKE_EVAL_KEY", "test-key")
    monkeypatch.setattr("evaluation.scorer.RagasScorer", FakeRagasScorer)

    gold_path = tmp_path / "gold.json"
    gold_path.write_text(
        json.dumps(
            {
                "test_cases": [
                    {
                        "id": "Q0001",
                        "gold": {
                            "answerability": "answerable",
                            "reference_answer_zh": "r",
                            "claims": [],
                            "evidence_sets": [],
                        },
                    },
                    {
                        "id": "Q0103",
                        "gold": {"answerability": "unanswerable", "reference_answer_zh": "r"},
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # First integrated run scored both cases.
    score_run(run_dir=sample_run_dir, gold_path=gold_path, profile=profile, env_file=None)
    assert scored_calls[-1] == ["Q0001", "Q0103"]

    # Simulate a later fill: Q0103 was re-collected after a previous failure, so
    # its old score record is a placeholder; Q0001's valid score must survive.
    scores_path = sample_run_dir / "scores.jsonl"
    lines = [
        line
        for line in scores_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    placeholder = json.dumps(
        {
            "case_id": "Q0103",
            "record_status": "agent_failure",
            "answerability": "unanswerable",
            "metrics": [
                {"metric": name, "status": "agent_failure"}
                for name in (
                    "factual_correctness",
                    "faithfulness",
                    "context_precision",
                    "context_recall",
                )
            ],
        },
        ensure_ascii=False,
    )
    rewritten = [
        placeholder if json.loads(line)["case_id"] == "Q0103" else line for line in lines
    ]
    scores_path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")

    scored, counts, _ = score_run(
        run_dir=sample_run_dir,
        gold_path=gold_path,
        profile=profile,
        env_file=None,
    )
    # Only the placeholder Q0103 is re-scored; Q0001 is preserved untouched.
    assert scored_calls[-1] == ["Q0103"]
    assert len(scored) == 2
    records = {
        json.loads(line)["case_id"]: json.loads(line)
        for line in scores_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert set(records) == {"Q0001", "Q0103"}
    assert records["Q0103"]["refusal_basis"] == "structural"
    assert records["Q0001"]["record_status"] == "completed"
    assert (sample_run_dir / "scores.legacy.jsonl").is_file()
    assert not (sample_run_dir / "scores.jsonl.tmp").exists()
    assert counts["completed"] == 2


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


def _unanswerable_metrics() -> dict[str, CapturedMetric]:
    return {
        "factual_correctness": CapturedMetric("factual_correctness"),
        "faithfulness": CapturedMetric("faithfulness"),
        "context_precision": CapturedMetric("context_precision"),
        "context_recall": CapturedMetric("context_recall"),
    }


def test_structural_refusal_skips_semantic_judge() -> None:
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics())
    case = _unanswerable_case(outcome="insufficient_evidence")
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is True
    assert result.refusal_basis == "structural"
    assert result.refusal_verdict is None
    assert result.refusal_judge_error is None
    assert judge.calls == 0


def test_semantic_refusal_holds_sets_basis_semantic() -> None:
    verdict = _semantic_verdict(refused=True, asserts=False)
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics(), verdict=verdict)
    case = _unanswerable_case()
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is True
    assert result.refusal_basis == "semantic"
    assert result.refusal_verdict == verdict
    assert result.refusal_judge_error is None
    assert judge.calls == 1
    assert "不必然，缺乏证据支持。" in judge.prompts[0]


def test_semantic_refusal_denial_counts_as_refusal() -> None:
    verdict = _semantic_verdict(refused=True, asserts=True)
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics(), verdict=verdict)
    case = _unanswerable_case(response="结论：否，两种方法不会在任意图像上产生相同分区。")
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is True
    assert result.refusal_basis == "semantic"
    assert result.refusal_verdict == verdict
    assert judge.calls == 1


def test_semantic_refusal_positive_answer_not_refusal() -> None:
    verdict = _semantic_verdict(refused=False, asserts=True)
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics(), verdict=verdict)
    case = _unanswerable_case(response="答案是 X，DeepWalk 一定更准。")
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is False
    assert result.refusal_basis == "none"
    assert result.refusal_verdict == verdict
    assert judge.calls == 1


def test_semantic_refusal_not_expressed_sets_basis_none() -> None:
    verdict = _semantic_verdict(refused=False, asserts=False)
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics(), verdict=verdict)
    case = _unanswerable_case(response="DeepWalk 在动态图上表现更好。")
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is False
    assert result.refusal_basis == "none"
    assert result.refusal_verdict == verdict


def test_semantic_refusal_error_falls_back_to_error_basis() -> None:
    scorer, judge = _scorer_with_fake_judge(
        _unanswerable_metrics(),
        error=RuntimeError("provider down"),
    )
    scorer.provider_retries = 0
    case = _unanswerable_case()
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is False
    assert result.refusal_basis == "error"
    assert result.refusal_verdict is None
    assert result.refusal_judge_error is not None
    assert "provider down" in result.refusal_judge_error
    assert judge.calls == 1


def test_answerable_substantive_answer_is_not_false_refusal() -> None:
    metrics = _unanswerable_metrics()
    scorer, judge = _scorer_with_fake_judge(
        metrics,
        verdict=_semantic_verdict(refused=False, asserts=True),
    )
    case = _completed_case("Q0001")
    case.assistant_content = "不确定样本不会被强行指定为 0/1。"
    result = asyncio.run(scorer.score_one(case, _gold("Q0001", answerable=True)))
    assert judge.calls == 1
    assert result.false_refusal is False
    assert result.refusal_basis == "none"
    assert result.refusal_verdict == judge.verdict


def test_answerable_refusal_is_false_refusal() -> None:
    metrics = _unanswerable_metrics()
    scorer, judge = _scorer_with_fake_judge(
        metrics,
        verdict=_semantic_verdict(refused=True, asserts=False),
    )
    case = _completed_case("Q0001")
    case.assistant_content = "无法回答，资料不足。"
    result = asyncio.run(scorer.score_one(case, _gold("Q0001", answerable=True)))
    assert judge.calls == 1
    assert result.false_refusal is True
    assert result.refusal_basis == "semantic"
    assert result.refusal_verdict == judge.verdict


def test_answerable_structural_refusal_skips_semantic_judge() -> None:
    metrics = _unanswerable_metrics()
    scorer, judge = _scorer_with_fake_judge(metrics)
    case = _completed_case("Q0001")
    case.outcome = "insufficient_evidence"
    result = asyncio.run(scorer.score_one(case, _gold("Q0001", answerable=True)))
    assert judge.calls == 0
    assert result.false_refusal is True
    assert result.refusal_basis == "structural"


def test_answerable_judge_error_falls_back_error_basis() -> None:
    metrics = _unanswerable_metrics()
    scorer, judge = _scorer_with_fake_judge(
        metrics,
        error=RuntimeError("provider down"),
    )
    scorer.provider_retries = 0
    case = _completed_case("Q0001")
    result = asyncio.run(scorer.score_one(case, _gold("Q0001", answerable=True)))
    assert judge.calls == 1
    assert result.false_refusal is False
    assert result.refusal_basis == "error"
    assert result.refusal_judge_error is not None
    assert "provider down" in result.refusal_judge_error


def test_q0103_real_answer_fixture_judges_semantic() -> None:
    """The real Q0103 answer-shaped negation must land on basis=semantic."""
    from evaluation.dataset import SemanticRefusalVerdict

    real_answer = (
        "不必然。基于 DeepWalk 论文本身（P01_DeepWalk.pdf），没有任何证据支持 DeepWalk 在带时间戳的"
        "动态社交网络上一定会比静态图嵌入方法更准确地预测下一周新增的好友关系。……判定\"DeepWalk "
        "一定比静态图嵌入方法更准确地预测下一周新增好友关系\"缺乏论文证据支撑，且从方法本质看 "
        "DeepWalk 恰恰不利用时间戳信息，无法保证其在动态边预测任务上的优势。……不能确证其在特定"
        "动态任务上的绝对表现。"
    )
    verdict = SemanticRefusalVerdict(
        refused_semantically=True,
        asserts_definite_conclusion=False,
        reason="明确表达缺乏证据且未断言确定比较结论",
    )
    scorer, judge = _scorer_with_fake_judge(_unanswerable_metrics(), verdict=verdict)
    case = _unanswerable_case(response=real_answer)
    result = asyncio.run(scorer.score_one(case, _gold("Q0103", answerable=False)))
    assert result.correct_refusal is True
    assert result.refusal_basis == "semantic"
    assert result.refusal_verdict == verdict
    assert judge.calls == 1


class SleepingMetric:
    def __init__(self, name: str):
        self.name = name
        self.calls = 0

    async def ascore(self, **kwargs):
        self.calls += 1
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


def test_call_metric_retries_transient_error_then_records_score_error(monkeypatch) -> None:
    import evaluation.scorer as scorer_module

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(scorer_module.asyncio, "sleep", no_sleep)
    metric = CapturedMetric("faithfulness", error=TimeoutError("boom"))
    metric.failures_left = 99
    scorer = _scorer_with_fake_metrics({"faithfulness": metric})
    scorer.provider_retries = 2

    result = asyncio.run(scorer._call_metric(metric, case_id="Q0001"))

    assert result.status == "score_error"
    assert result.error_code == "TimeoutError"
    assert result.retries == 3
    assert len(metric.calls) == 3


def test_call_metric_recovers_after_transient_failures(monkeypatch) -> None:
    import evaluation.scorer as scorer_module

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(scorer_module.asyncio, "sleep", no_sleep)
    metric = CapturedMetric("faithfulness", value=0.8, error=TimeoutError("boom"))
    metric.failures_left = 2
    scorer = _scorer_with_fake_metrics({"faithfulness": metric})
    scorer.provider_retries = 2

    result = asyncio.run(scorer._call_metric(metric, case_id="Q0001"))

    assert result.status == "numeric"
    assert result.value == 0.8
    assert result.retries == 2
    assert len(metric.calls) == 3


def test_score_all_enforces_case_timeout_and_reports_error() -> None:
    metrics = {name: SleepingMetric(name) for name in ANSWERABLE_METRICS}
    scorer = _scorer_with_fake_metrics(metrics)
    scorer.case_timeout_seconds = 0.1
    scorer.provider_retries = 0

    results = asyncio.run(
        scorer.score_all([_completed_case("Q0001")], {"Q0001": _gold("Q0001")})
    )

    assert len(results) == 1
    result = results[0]
    assert all(item.status == "score_error" for item in result.metrics)
    assert all(item.error_code == "case_timeout" for item in result.metrics)


def test_score_all_emits_progress_logs(capsys) -> None:
    metrics = {name: CapturedMetric(name) for name in ANSWERABLE_METRICS}
    scorer = _scorer_with_fake_metrics(metrics)

    asyncio.run(scorer.score_all([_completed_case("Q0001")], {"Q0001": _gold("Q0001")}))

    stderr = capsys.readouterr().err
    assert "[score] score_all start" in stderr
    assert "case done case=Q0001" in stderr
    assert "[score] score_all done" in stderr

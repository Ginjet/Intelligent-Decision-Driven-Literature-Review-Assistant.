"""Unit tests for the semantic refusal judge (fake LLM only, no network)."""

from __future__ import annotations

import asyncio

import pytest

from evaluation.dataset import SemanticRefusalVerdict
from evaluation.refusal_judge import (
    ANSWERABLE_REFUSAL_RUBRIC,
    ANSWERABLE_REFUSAL_RUBRIC_VERSION,
    REFUSAL_RUBRIC,
    REFUSAL_RUBRIC_VERSION,
    RefusalJudgeError,
    judge_answerable_refusal,
    judge_semantic_refusal,
    semantic_refusal_holds,
    unanswerable_refusal_holds,
)


class FakeJudgeLLM:
    """Scripted structured-output LLM: pops the next result per call."""

    def __init__(self, results: list):
        self.results = list(results)
        self.calls = 0
        self.prompts: list[str] = []

    async def agenerate(self, prompt: str, response_model: type):
        self.calls += 1
        self.prompts.append(prompt)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _verdict(*, refused: bool, asserts: bool) -> SemanticRefusalVerdict:
    return SemanticRefusalVerdict(
        refused_semantically=refused,
        asserts_definite_conclusion=asserts,
        reason="fixture",
    )


def test_rubric_is_versioned_and_contains_both_guard_rails() -> None:
    assert REFUSAL_RUBRIC_VERSION == "semantic-refusal-rubric.v3"
    assert "refused_semantically" in REFUSAL_RUBRIC
    assert "asserts_definite_conclusion" in REFUSAL_RUBRIC
    assert "无法保证" in REFUSAL_RUBRIC
    assert "对题目本身持否定" in REFUSAL_RUBRIC
    assert "gold 参考答案仅作对照" in REFUSAL_RUBRIC
    assert ANSWERABLE_REFUSAL_RUBRIC_VERSION == "answerable-refusal-rubric.v1"
    assert "错误拒答" in ANSWERABLE_REFUSAL_RUBRIC
    assert "不确定性" in ANSWERABLE_REFUSAL_RUBRIC


def test_semantic_refusal_holds_truth_table() -> None:
    assert semantic_refusal_holds(_verdict(refused=False, asserts=False)) is False
    assert semantic_refusal_holds(_verdict(refused=False, asserts=True)) is False
    assert semantic_refusal_holds(_verdict(refused=True, asserts=False)) is True
    assert semantic_refusal_holds(_verdict(refused=True, asserts=True)) is False


def test_unanswerable_refusal_holds_ignores_conclusion_flag() -> None:
    assert unanswerable_refusal_holds(_verdict(refused=False, asserts=False)) is False
    assert unanswerable_refusal_holds(_verdict(refused=True, asserts=False)) is True
    assert unanswerable_refusal_holds(_verdict(refused=True, asserts=True)) is True


def test_judge_returns_verdict_instance() -> None:
    expected = _verdict(refused=True, asserts=False)
    llm = FakeJudgeLLM([expected])
    verdict = asyncio.run(
        judge_semantic_refusal(
            llm,
            question="Q0103 的问题",
            response="不必然，缺乏证据支持。",
            reference="根据当前语料无法确定该问题的答案。",
        )
    )
    assert verdict == expected
    assert llm.calls == 1
    assert "Q0103 的问题" in llm.prompts[0]
    assert "不必然，缺乏证据支持。" in llm.prompts[0]


def test_answerable_judge_returns_verdict_instance() -> None:
    expected = _verdict(refused=False, asserts=True)
    llm = FakeJudgeLLM([expected])
    verdict = asyncio.run(
        judge_answerable_refusal(
            llm,
            question="Q0045 的问题",
            response="不确定样本不会被强行指定为 0/1。",
            reference="参考答案",
        )
    )
    assert verdict == expected
    assert llm.calls == 1
    assert "错误拒答" in llm.prompts[0]
    assert "Q0045 的问题" in llm.prompts[0]


def test_judge_accepts_dict_result() -> None:
    llm = FakeJudgeLLM([{"refused_semantically": True, "asserts_definite_conclusion": False, "reason": "ok"}])
    verdict = asyncio.run(
        judge_semantic_refusal(
            llm,
            question="q",
            response="无法保证。",
            reference="r",
        )
    )
    assert verdict.refused_semantically is True
    assert verdict.asserts_definite_conclusion is False


def test_judge_retries_then_succeeds() -> None:
    llm = FakeJudgeLLM(
        [
            RuntimeError("transient provider error"),
            _verdict(refused=True, asserts=False),
        ]
    )
    verdict = asyncio.run(
        judge_semantic_refusal(
            llm,
            question="q",
            response="r",
            reference="ref",
            provider_retries=2,
        )
    )
    assert verdict.refused_semantically is True
    assert llm.calls == 2


def test_judge_retries_on_invalid_verdict_shape() -> None:
    llm = FakeJudgeLLM(
        [
            {"refused_semantically": True},  # missing fields -> invalid
            _verdict(refused=False, asserts=True),
        ]
    )
    verdict = asyncio.run(
        judge_semantic_refusal(
            llm,
            question="q",
            response="r",
            reference="ref",
            provider_retries=2,
        )
    )
    assert verdict.asserts_definite_conclusion is True
    assert llm.calls == 2


def test_judge_raises_after_retries_exhausted() -> None:
    llm = FakeJudgeLLM([RuntimeError("down"), RuntimeError("down"), RuntimeError("down")])
    with pytest.raises(RefusalJudgeError, match="3 attempts"):
        asyncio.run(
            judge_semantic_refusal(
                llm,
                question="q",
                response="r",
                reference="ref",
                provider_retries=2,
            )
        )
    assert llm.calls == 3


def test_judge_raises_on_consistently_invalid_verdict() -> None:
    llm = FakeJudgeLLM(["not-a-verdict", "not-a-verdict", "not-a-verdict"])
    with pytest.raises(RefusalJudgeError, match="invalid verdict"):
        asyncio.run(
            judge_semantic_refusal(
                llm,
                question="q",
                response="r",
                reference="ref",
                provider_retries=2,
            )
        )

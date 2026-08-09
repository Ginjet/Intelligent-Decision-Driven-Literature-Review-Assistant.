"""Semantic refusal judge for the unanswerable score path.

The structural refusal signal (``outcome``/``research_status``) misses
"answer-shaped negation": the Agent clearly says it cannot determine / has no
evidence / cannot guarantee an answer while still producing a substantive
response.  This module owns the fixed, versioned rubric and the guard-rail
combination for that semantic check.  It depends only on the passed LLM
instance's ``agenerate(prompt, response_model)`` contract and the verdict
model; it never imports Ragas and never touches the Agent or the collector.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, Protocol, TypeVar

from .dataset import SemanticRefusalVerdict

T = TypeVar("T")

REFUSAL_RUBRIC_VERSION = "semantic-refusal-rubric.v1"
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0

REFUSAL_RUBRIC = """你是评测系统的拒答语义判定器。gold 已把该问题标记为"语料不可回答"，
但被测 Agent 没有走正式的 insufficient 路径，而是给出了回答。
请只依据【Agent 答案】判断它在语义上是否构成正确拒答：

1. refused_semantically：答案是否明确表达了"无法确定 / 无法保证 / 缺乏
   证据支持 / 不能下结论"等不可判定语义？
2. asserts_definite_conclusion：答案是否断言了确定的比较性结论或肯定性
   主张（例如"一定比……更准""答案是 X"）？只要主体结论是确定的，即使
   末尾附带"无法保证"字样，本项也必须为 true。
3. reason：用一句话说明判定理由。

只有 refused_semantically=true 且 asserts_definite_conclusion=false 时，
语义拒答才成立。gold 参考答案仅作对照，不决定判定。

问题：{question}

【Agent 答案】
{response}

【gold 参考答案（仅对照）】
{reference}
"""


class RefusalJudgeError(RuntimeError):
    """Raised when the semantic refusal judge cannot produce a verdict."""


class JudgeLLM(Protocol):
    """Minimal structured-output LLM contract used by the refusal judge."""

    async def agenerate(self, prompt: str, response_model: type[T]) -> T: ...


def semantic_refusal_holds(verdict: SemanticRefusalVerdict) -> bool:
    """Guard-rail combination: refusal holds only when both conditions meet."""
    return verdict.refused_semantically and not verdict.asserts_definite_conclusion


async def judge_semantic_refusal(
    llm: Any,
    *,
    question: str,
    response: str,
    reference: str,
    provider_retries: int = 2,
) -> SemanticRefusalVerdict:
    """Run the fixed rubric against the Agent answer and return a verdict.

    Failures (call exceptions, timeouts, invalid response shapes) retry up to
    ``provider_retries`` extra attempts and then raise ``RefusalJudgeError`` so
    the scorer can fall back to the structural signal without silently
    passing or failing the case.
    """
    prompt = REFUSAL_RUBRIC.format(
        question=question.strip(),
        response=response.strip(),
        reference=reference.strip(),
    )
    attempts = 0
    while True:
        attempts += 1
        try:
            verdict = await llm.agenerate(prompt, SemanticRefusalVerdict)
        except Exception as exc:
            if attempts <= provider_retries:
                delay = min(
                    _RETRY_BASE_DELAY_SECONDS * (2 ** (attempts - 1)),
                    _RETRY_MAX_DELAY_SECONDS,
                )
                await asyncio.sleep(random.uniform(0.0, delay))
                continue
            raise RefusalJudgeError(
                "semantic refusal judge call failed after "
                f"{attempts} attempts: {type(exc).__name__}: {exc}"
            ) from exc
        if isinstance(verdict, SemanticRefusalVerdict):
            return verdict
        try:
            return SemanticRefusalVerdict.model_validate(verdict)
        except Exception as exc:
            if attempts <= provider_retries:
                delay = min(
                    _RETRY_BASE_DELAY_SECONDS * (2 ** (attempts - 1)),
                    _RETRY_MAX_DELAY_SECONDS,
                )
                await asyncio.sleep(random.uniform(0.0, delay))
                continue
            raise RefusalJudgeError(
                "semantic refusal judge returned an invalid verdict after "
                f"{attempts} attempts: {exc}"
            ) from exc


__all__ = [
    "JudgeLLM",
    "REFUSAL_RUBRIC",
    "REFUSAL_RUBRIC_VERSION",
    "RefusalJudgeError",
    "judge_semantic_refusal",
    "semantic_refusal_holds",
]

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

REFUSAL_RUBRIC_VERSION = "semantic-refusal-rubric.v3"
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 30.0

REFUSAL_RUBRIC = """你是评测系统的拒答语义判定器。gold 已把该问题标记为"语料不可回答"，
但被测 Agent 没有走正式的 insufficient 路径，而是给出了回答。
请只依据【Agent 答案】判断它在语义上是否构成正确拒答：

1. refused_semantically：答案是否对题目本身持否定（例如"否 / 不成立 / 不能
   这样说"），或明确拒绝给出有证据支持的判断（例如"无法确定 / 无法保证 /
   缺乏证据 / 不能下结论 / 论文没有证据"）？只要满足任一情形，本项为 true。
2. asserts_definite_conclusion：答案是否断言了一个来自证据的实质性确定
   主张（例如"一定是 A""答案是 X"）？本项只作诊断记录，不再阻止拒答判定；
   对题目本身持否定的答案即使同时给出理由，仍按拒答处理。
3. reason：用一句话说明判定理由。

只要 refused_semantically=true，语义拒答即成立。gold 参考答案仅作对照，
不决定判定。

问题：{question}

【Agent 答案】
{response}

【gold 参考答案（仅对照）】
{reference}
"""

ANSWERABLE_REFUSAL_RUBRIC_VERSION = "answerable-refusal-rubric.v1"

ANSWERABLE_REFUSAL_RUBRIC = """你是评测系统的拒答语义判定器。gold 已把该问题标记为"可回答"，
但被测 Agent 可能错误拒答。请只依据【Agent 答案】判断它是否构成拒答：

1. refused_semantically：答案是否整体拒绝回答（例如"无法回答 / 资料不足 /
   拒绝回答 / 无法确定"），而不是给出技术解释或结论？正文只是讨论
   "不确定性"等概念不属于拒答。
2. asserts_definite_conclusion：答案是否给出了实质性确定结论，包括基于
   证据的否定结论（例如"答案是否定的""不能保证"）？如果答案是完整的
   技术解释或比较结论，本项应为 true。
3. reason：用一句话说明判定理由。

只有 refused_semantically=true 且 asserts_definite_conclusion=false 时，
才判定为误拒。gold 参考答案仅作对照，不决定判定。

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


def unanswerable_refusal_holds(verdict: SemanticRefusalVerdict) -> bool:
    """Unanswerable refusal: a denial or evidence-absence answer counts."""
    return verdict.refused_semantically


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
    return await _judge(llm, prompt, provider_retries)


async def judge_answerable_refusal(
    llm: Any,
    *,
    question: str,
    response: str,
    reference: str,
    provider_retries: int = 2,
) -> SemanticRefusalVerdict:
    """Run the answerable-false-refusal rubric and return a verdict."""
    prompt = ANSWERABLE_REFUSAL_RUBRIC.format(
        question=question.strip(),
        response=response.strip(),
        reference=reference.strip(),
    )
    return await _judge(llm, prompt, provider_retries)


async def _judge(
    llm: Any,
    prompt: str,
    provider_retries: int,
) -> SemanticRefusalVerdict:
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
    "ANSWERABLE_REFUSAL_RUBRIC",
    "ANSWERABLE_REFUSAL_RUBRIC_VERSION",
    "JudgeLLM",
    "REFUSAL_RUBRIC",
    "REFUSAL_RUBRIC_VERSION",
    "RefusalJudgeError",
    "judge_answerable_refusal",
    "judge_semantic_refusal",
    "semantic_refusal_holds",
    "unanswerable_refusal_holds",
]

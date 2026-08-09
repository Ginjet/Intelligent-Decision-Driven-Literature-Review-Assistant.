"""Versioned prompts and strict JSON schemas for question-reference audits."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .contracts import QuestionReferenceInput, ValidationIssue


PROMPT_VERSION = "question-reference-prompt.v1"


REWRITE_SYSTEM_PROMPT = """你是评测题干指代审核器。你的唯一任务是判断单轮题干是否只靠题干本身
就能确定目标论文或方法，并只修复缺失、不明确的论文、方法、作者或上下文指代。
每道题允许你看到完整 gold（参考答案、claims、evidence 归属和 quote），但禁止把参考答案、
结论、公式值、额外提示或任何答案信息写入题干。合法结论只有三类：
1. unchanged：题干在单轮十论文 scope 中已经自包含，candidate_question_zh 必须为 null，
   referent_changes 必须为空。
2. rewrite_referent：只做语义指代补全或替换，candidate_question_zh 必须非空且不能等于原题，
   referent_changes 至少一项。
3. unresolved：gold 与 manifest 不足以确定合法指代修正，不生成可发布 candidate。
禁止文风润色、改变考查点、改变难度、改变 answerability、缩写答案、删除限制条件或补公式结论。
发现其他 gold 问题只写入 audit_findings，绝不自动修复。输出必须是严格 JSON。"""


REWRITE_USER_TEMPLATE = """请审核以下单轮评测题干。

case_id: {case_id}
原始题干: {original_question_zh}
answerability: {answerability}
参考答案: {reference_answer_zh}
claims: {claims}
为什么不可答: {why_unanswerable}

目标论文（含固定常用别名）:
{target_papers}

gold 证据/最接近上下文（只用于理解归属，不读取 PDF）:
{evidence_contexts}

请输出严格 JSON。"""


VALIDATION_SYSTEM_PROMPT = """你是独立的题干验证器。你不依赖审核模型的隐藏推理，只根据原 case、
候选题干、结构化修改说明和相同的 gold 上下文判断候选题干是否合格。
你必须逐项判断：self_contained、target_alignment、semantic_equivalence、
answerability_preserved、no_answer_leakage、referent_only_edit。
verdict=pass 要求全部 checks 为 true 且 issues 为空；verdict=fail 要求给出结构化 issues，
每项 issue 包含 code、message 和 rewrite_guidance；无法用现有 gold 判断时返回 unresolved。
unchanged 候选题干也必须进入验证，确认原题确实自包含。输出必须是严格 JSON。"""


VALIDATION_USER_TEMPLATE = """请验证以下候选题干。

case_id: {case_id}
原始题干: {original_question_zh}
候选题干: {candidate_question_zh}
审核决定: {decision}
结构化修改:
{referent_changes}
审核理由: {reason}

answerability: {answerability}
参考答案: {reference_answer_zh}
claims: {claims}
为什么不可答: {why_unanswerable}
目标论文（含固定常用别名）:
{target_papers}
gold 证据/最接近上下文:
{evidence_contexts}

请输出严格 JSON。"""


REFERENT_CHANGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {
            "type": "string",
            "enum": ["paper", "method", "author", "contextual_subject"],
        },
        "original_expression": {"type": "string", "minLength": 1, "maxLength": 500},
        "replacement_expression": {"type": "string", "minLength": 1, "maxLength": 500},
        "target_paper_ids": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 16,
        },
    },
    "required": [
        "kind",
        "original_expression",
        "replacement_expression",
        "target_paper_ids",
    ],
    "additionalProperties": False,
}


REWRITE_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "case_id": {"type": "string", "minLength": 1},
        "decision": {"type": "string", "enum": ["unchanged", "rewrite_referent", "unresolved"]},
        "candidate_question_zh": {
            "anyOf": [{"type": "string", "minLength": 1, "maxLength": 4000}, {"type": "null"}],
        },
        "referent_changes": {
            "type": "array",
            "maxItems": 32,
            "items": REFERENT_CHANGE_SCHEMA,
        },
        "reason": {"type": "string", "minLength": 1, "maxLength": 4000},
        "audit_findings": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "maxLength": 2000},
        },
    },
    "required": [
        "case_id",
        "decision",
        "candidate_question_zh",
        "referent_changes",
        "reason",
        "audit_findings",
    ],
    "additionalProperties": False,
}


VALIDATION_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "case_id": {"type": "string", "minLength": 1},
        "verdict": {"type": "string", "enum": ["pass", "fail", "unresolved"]},
        "checks": {
            "type": "object",
            "properties": {
                "self_contained": {"type": "boolean"},
                "target_alignment": {"type": "boolean"},
                "semantic_equivalence": {"type": "boolean"},
                "answerability_preserved": {"type": "boolean"},
                "no_answer_leakage": {"type": "boolean"},
                "referent_only_edit": {"type": "boolean"},
            },
            "required": [
                "self_contained",
                "target_alignment",
                "semantic_equivalence",
                "answerability_preserved",
                "no_answer_leakage",
                "referent_only_edit",
            ],
            "additionalProperties": False,
        },
        "issues": {
            "type": "array",
            "maxItems": 64,
            "items": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "minLength": 1, "maxLength": 120},
                    "message": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "rewrite_guidance": {"type": "string", "maxLength": 2000},
                },
                "required": ["code", "message", "rewrite_guidance"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["case_id", "verdict", "checks", "issues"],
    "additionalProperties": False,
}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _paper_block(inputs: QuestionReferenceInput) -> str:
    values = [
        f"- {item.paper_id}: {item.title}（{', '.join(item.aliases) if item.aliases else '无'}）"
        for item in inputs.target_papers
    ]
    return "\n".join(values)


def _evidence_block(inputs: QuestionReferenceInput) -> str:
    if not inputs.evidence_contexts:
        return "（无）"
    values = []
    for index, item in enumerate(inputs.evidence_contexts, start=1):
        fields = [f"paper_id={item.get('paper_id')}"]
        for key in ("section", "source_label", "quote_en", "insufficiency", "supports_claims"):
            if item.get(key) is not None:
                fields.append(f"{key}={item[key]}")
        values.append(f"{index}. " + "; ".join(fields))
    return "\n".join(values)


def rewrite_user_prompt(
    inputs: QuestionReferenceInput,
    *,
    previous_issues: list[ValidationIssue] | None = None,
) -> str:
    payload = {
        "case_id": inputs.case_id,
        "original_question_zh": inputs.original_question_zh,
        "answerability": inputs.answerability,
        "reference_answer_zh": inputs.reference_answer_zh,
        "claims": _json(inputs.claims),
        "why_unanswerable": inputs.why_unanswerable,
        "target_papers": _paper_block(inputs),
        "evidence_contexts": _evidence_block(inputs),
    }
    prompt = REWRITE_USER_TEMPLATE.format(**payload)
    if previous_issues:
        issues = "\n".join(
            f"- [{item.code}] {item.message}；guidance: {item.rewrite_guidance}"
            for item in previous_issues
        )
        prompt += f"\n\n上一版验证失败，请只按这些结构化 issue 修正：\n{issues}"
    return prompt


def validation_user_prompt(
    inputs: QuestionReferenceInput,
    *,
    candidate_question_zh: str,
    decision: str,
    reason: str,
    referent_changes: list[dict[str, Any]],
) -> str:
    payload = {
        "case_id": inputs.case_id,
        "original_question_zh": inputs.original_question_zh,
        "candidate_question_zh": candidate_question_zh,
        "decision": decision,
        "referent_changes": _json(referent_changes),
        "reason": reason,
        "answerability": inputs.answerability,
        "reference_answer_zh": inputs.reference_answer_zh,
        "claims": _json(inputs.claims),
        "why_unanswerable": inputs.why_unanswerable,
        "target_papers": _paper_block(inputs),
        "evidence_contexts": _evidence_block(inputs),
    }
    return VALIDATION_USER_TEMPLATE.format(**payload)


def prompt_hashes() -> dict[str, str]:
    return {
        "rewrite_system": hashlib.sha256(REWRITE_SYSTEM_PROMPT.encode("utf-8")).hexdigest(),
        "rewrite_user_template": hashlib.sha256(REWRITE_USER_TEMPLATE.encode("utf-8")).hexdigest(),
        "validation_system": hashlib.sha256(VALIDATION_SYSTEM_PROMPT.encode("utf-8")).hexdigest(),
        "validation_user_template": hashlib.sha256(VALIDATION_USER_TEMPLATE.encode("utf-8")).hexdigest(),
        "rewrite_schema": hashlib.sha256(_json(REWRITE_DECISION_SCHEMA).encode("utf-8")).hexdigest(),
        "validation_schema": hashlib.sha256(_json(VALIDATION_DECISION_SCHEMA).encode("utf-8")).hexdigest(),
    }


__all__ = [
    "PROMPT_VERSION",
    "REWRITE_DECISION_SCHEMA",
    "REWRITE_SYSTEM_PROMPT",
    "REWRITE_USER_TEMPLATE",
    "VALIDATION_DECISION_SCHEMA",
    "VALIDATION_SYSTEM_PROMPT",
    "VALIDATION_USER_TEMPLATE",
    "prompt_hashes",
    "rewrite_user_prompt",
    "validation_user_prompt",
]

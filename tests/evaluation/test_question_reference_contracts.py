from __future__ import annotations

import pytest
from pydantic import ValidationError

from evaluation.question_reference.contracts import (
    RewriteDecision,
    ValidationDecision,
    ValidationIssue,
)

from question_reference_fixtures import default_checks, rewrite_decision, validation_decision


def test_rewrite_decision_contracts_are_strict():
    unchanged = RewriteDecision.model_validate(rewrite_decision("Q0001"))
    assert unchanged.decision == "unchanged"
    assert unchanged.candidate_question_zh is None

    rewrite = RewriteDecision.model_validate(
        rewrite_decision(
            "Q0001",
            decision="rewrite_referent",
            candidate="P05 方法在归一化割中的具体步骤是什么？",
            referent_changes=[
                {
                    "kind": "method",
                    "original_expression": "该方法",
                    "replacement_expression": "P05 方法",
                    "target_paper_ids": ["P05"],
                }
            ],
        )
    )
    assert rewrite.referent_changes[0].kind == "method"

    with pytest.raises(ValidationError):
        RewriteDecision.model_validate(
            {
                "case_id": "Q0001",
                "decision": "rewrite_referent",
                "candidate_question_zh": "same",
                "referent_changes": [],
                "reason": "reason",
                "audit_findings": [],
            }
        )
    with pytest.raises(ValidationError):
        RewriteDecision.model_validate(
            {
                "case_id": "Q0001",
                "decision": "unresolved",
                "candidate_question_zh": "not allowed",
                "referent_changes": [],
                "reason": "reason",
                "audit_findings": [],
            }
        )


def test_validation_decision_requires_pass_all_true():
    passed = ValidationDecision.model_validate(validation_decision("Q0001", verdict="pass"))
    assert passed.checks.all_true()

    failing_checks = default_checks()
    failing_checks["referent_only_edit"] = False
    failed = ValidationDecision.model_validate(
        validation_decision(
            "Q0001",
            verdict="fail",
            checks=failing_checks,
            issues=[ValidationIssue(code="styling", message="non-referent edit", rewrite_guidance="revert").model_dump()],
        )
    )
    assert failed.verdict == "fail"

    with pytest.raises(ValidationError):
        ValidationDecision.model_validate(validation_decision("Q0001", verdict="pass", issues=[{"code": "x", "message": "y", "rewrite_guidance": "z"}]))
    with pytest.raises(ValidationError):
        ValidationDecision.model_validate(validation_decision("Q0001", verdict="fail"))

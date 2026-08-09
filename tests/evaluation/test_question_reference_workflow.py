from __future__ import annotations

from pathlib import Path

import pytest

from pageindex_agent.config import ModelProfile
from evaluation.question_reference.dataset import (
    build_question_reference_inputs,
    load_dataset,
    load_manifest,
)
from evaluation.question_reference.prompts import PROMPT_VERSION, prompt_hashes
from evaluation.question_reference.workflow import (
    QuestionReferenceWorkflow,
    WorkflowError,
)

from question_reference_fixtures import (
    FakeProvider,
    make_all_pass_provider,
    rewrite_decision,
    validation_decision,
    write_fixtures,
)


def _profile() -> ModelProfile:
    return ModelProfile(
        provider="openai-compatible",
        model="deepseek-v4-flash",
        base_url="https://opencode.ai/zen/go/v1",
        wire_api="responses",
        credential_env="DEEPSEEK_API_KEY",
        vision=False,
    )


def _workflow(tmp_path: Path, provider, *, case_count: int = 3, run_id: str = "run_1", create: bool = True):
    if create:
        dataset_path, manifest_path = write_fixtures(tmp_path, case_count=case_count)
    else:
        dataset_path = tmp_path / "dataset.json"
        manifest_path = tmp_path / "manifest.json"
    dataset, dataset_sha256 = load_dataset(dataset_path, expected_case_count=case_count)
    manifest, manifest_sha256 = load_manifest(manifest_path)
    inputs = build_question_reference_inputs(dataset, manifest)
    workflow = QuestionReferenceWorkflow(
        run_id=run_id,
        run_dir=tmp_path / run_id,
        provider=provider,
        dataset=dataset,
        manifest=manifest,
        inputs=inputs,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        profile_name="opencode-deepseek-v4-flash",
        profile=_profile(),
        prompt_version=PROMPT_VERSION,
        prompt_hashes=prompt_hashes(),
    )
    if create:
        workflow.ensure_new_run()
    return workflow, dataset_path, manifest_path


def test_unchanged_case_still_runs_validation_and_passes(tmp_path):
    provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001")}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, provider, case_count=3)

    result = workflow.run(case_ids=["Q0001"])
    status = workflow.status()

    assert result["results"]["Q0001"] == "passed"
    assert status["passed"] == 1
    state = status["cases"][0]
    assert state["final_question_zh"] == provider.rewrite_calls[0]["question_input"].original_question_zh
    assert len(provider.validation_calls) == 1


def test_ambiguous_case_is_rewritten_after_validator_guidance(tmp_path):
    original = "旧题干没有方法主体"
    provider = FakeProvider(
        rewrite_script=[
            {
                "parsed": rewrite_decision(
                    "Q0002",
                    decision="rewrite_referent",
                    candidate=original + "（改一）",
                    referent_changes=[
                        {
                            "kind": "method",
                            "original_expression": "该法",
                            "replacement_expression": "P02 方法",
                            "target_paper_ids": ["P02"],
                        }
                    ],
                )
            },
            {
                "parsed": rewrite_decision(
                    "Q0002",
                    decision="rewrite_referent",
                    candidate=original + "（改二）",
                    referent_changes=[
                        {
                            "kind": "method",
                            "original_expression": "该法",
                            "replacement_expression": "P02 图卷积网络方法",
                            "target_paper_ids": ["P02"],
                        }
                    ],
                )
            },
        ],
        validation_script=[
            {
                "parsed": validation_decision(
                    "Q0002",
                    verdict="fail",
                    checks={
                        "self_contained": False,
                        "target_alignment": True,
                        "semantic_equivalence": True,
                        "answerability_preserved": True,
                        "no_answer_leakage": True,
                        "referent_only_edit": True,
                    },
                    issues=[
                        {
                            "code": "ambiguous_method",
                            "message": "method subject still ambiguous",
                            "rewrite_guidance": "name P02 explicitly",
                        }
                    ],
                )
            },
            {"parsed": validation_decision("Q0002")},
        ],
    )
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, provider, case_count=3)

    result = workflow.run(case_ids=["Q0002"])

    assert result["results"]["Q0002"] == "passed"
    state = next(item for item in workflow.status()["cases"] if item["case_id"] == "Q0002")
    assert state["attempt_count"] == 2
    assert state["final_question_zh"].endswith("（改二）")
    assert provider.validation_calls[0]["question_input"].case_id == "Q0002"
    assert len(provider.rewrite_calls) == 2


def test_three_failed_candidates_enter_unresolved(tmp_path):
    provider = FakeProvider(
        rewrite_script=[
            {"parsed": rewrite_decision("Q0003", decision="rewrite_referent", candidate=f"v{i}", referent_changes=[{"kind": "method", "original_expression": "x", "replacement_expression": f"y{i}", "target_paper_ids": ["P03"]}])}
            for i in range(1, 4)
        ],
        validation_script=[
            {
                "parsed": validation_decision(
                    "Q0003",
                    verdict="fail",
                    checks={
                        "self_contained": True,
                        "target_alignment": False,
                        "semantic_equivalence": True,
                        "answerability_preserved": True,
                        "no_answer_leakage": True,
                        "referent_only_edit": True,
                    },
                    issues=[{"code": "wrong_target", "message": "wrong paper", "rewrite_guidance": "fix"}],
                )
            }
            for _ in range(3)
        ],
    )
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, provider, case_count=3)

    result = workflow.run(case_ids=["Q0003"])

    assert result["results"]["Q0003"] == "unresolved"
    state = next(item for item in workflow.status()["cases"] if item["case_id"] == "Q0003")
    assert state["attempt_count"] == 3
    assert len(provider.rewrite_calls) == 3
    assert len(provider.validation_calls) == 3


def test_resume_skips_passed_cases_without_repeat_calls(tmp_path):
    first_provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001")}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, first_provider, case_count=3)
    workflow.run(case_ids=["Q0001"])

    second_provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001", decision="rewrite_referent", candidate="should not happen", referent_changes=[{"kind": "method", "original_expression": "x", "replacement_expression": "y", "target_paper_ids": ["P01"]}])}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    resumed, _dataset_path, _manifest_path = _workflow(tmp_path, second_provider, case_count=3, run_id="run_1", create=False)
    result = resumed.run(case_ids=["Q0001"])

    assert result["results"]["Q0001"] == "passed"
    assert second_provider.rewrite_calls == []
    assert second_provider.validation_calls == []


def test_resume_rejects_input_or_prompt_fingerprint_change(tmp_path):
    provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001")}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    workflow, dataset_path, manifest_path = _workflow(tmp_path, provider, case_count=3)
    workflow.run(case_ids=["Q0001"])

    with dataset_path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    changed_provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001")}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    resumed, _dataset_path, _manifest_path = _workflow(tmp_path, changed_provider, case_count=3, run_id="run_1", create=False)
    with pytest.raises(WorkflowError, match="dataset hash changed"):
        resumed.run(case_ids=["Q0001"])


def test_provider_error_preserves_state_and_resume_completes(tmp_path):
    class ExplodingValidationProvider(FakeProvider):
        def validate(self, **kwargs):
            self.validation_calls.append(kwargs)
            raise RuntimeError("temporary provider failure")

    first_provider = ExplodingValidationProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0002")}],
        validation_script=[],
    )
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, first_provider, case_count=3)
    result = workflow.run(case_ids=["Q0002"])
    assert "provider failed" in result["worker_errors"]["Q0002"]

    pending = next(
        item
        for item in workflow.store.load_case_states().values()
        if item.case_id == "Q0002"
    )
    assert pending.status == "pending_validation"

    second_provider = FakeProvider(
        rewrite_script=[],
        validation_script=[{"parsed": validation_decision("Q0002")}],
    )
    resumed, _dataset_path, _manifest_path = _workflow(tmp_path, second_provider, case_count=3, run_id="run_1", create=False)
    result = resumed.run(case_ids=["Q0002"])

    assert result["results"]["Q0002"] == "passed"
    assert len(second_provider.validation_calls) == 1


def test_concurrent_run_processes_all_cases(tmp_path):
    provider = make_all_pass_provider(case_count=3)
    workflow, _dataset_path, _manifest_path = _workflow(tmp_path, provider, case_count=3)

    result = workflow.run(workers=0)

    assert set(result["results"].values()) == {"passed"}
    status = workflow.status()
    assert status["passed"] == 3
    assert status["unresolved"] == 0

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pageindex_agent.config import ModelProfile
from evaluation.question_reference.dataset import (
    build_question_reference_inputs,
    load_dataset,
    load_manifest,
)
from evaluation.question_reference.prompts import PROMPT_VERSION, prompt_hashes
from evaluation.question_reference.publish import (
    PublicationError,
    prepare_publication_check,
    publish,
)
from evaluation.question_reference.workflow import QuestionReferenceWorkflow

from question_reference_fixtures import make_all_pass_provider, write_fixtures


def _profile() -> ModelProfile:
    return ModelProfile(
        provider="openai-compatible",
        model="deepseek-v4-flash",
        base_url="https://opencode.ai/zen/go/v1",
        wire_api="responses",
        credential_env="DEEPSEEK_API_KEY",
        vision=False,
    )


def _run_all_pass(tmp_path: Path, run_id: str = "pub_run") -> tuple[Path, Path, Path]:
    dataset_path, manifest_path = write_fixtures(tmp_path, case_count=115)
    dataset, dataset_sha256 = load_dataset(dataset_path)
    manifest, manifest_sha256 = load_manifest(manifest_path)
    inputs = build_question_reference_inputs(dataset, manifest)
    run_dir = tmp_path / run_id
    workflow = QuestionReferenceWorkflow(
        run_id=run_id,
        run_dir=run_dir,
        provider=make_all_pass_provider(),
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
    workflow.ensure_new_run()
    workflow.run()
    return run_dir, dataset_path, manifest_path


def _original_question(dataset_path: Path, case_id: str) -> str:
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    return next(item for item in dataset["test_cases"] if item["id"] == case_id)["input"]["question_zh"]


def test_publish_creates_v110_and_archives_v100(tmp_path):
    run_dir, dataset_path, manifest_path = _run_all_pass(tmp_path)
    archive = tmp_path / "archive"
    readme = tmp_path / "README.md"
    readme.write_text("# RAG Evaluation Dataset\n\n- clean 115-case v1.0.0 test set.\n", encoding="utf-8")

    result = publish(run_dir, dataset_path, manifest_path, archive_dir=archive, readme_path=readme)

    active_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    archived_manifest = json.loads((archive / "rag_eval_llm_adjudicated_gold_115_manifest_v1.0.0.json").read_text(encoding="utf-8"))
    assert active_manifest["dataset_version"] == "1.1.0"
    assert archived_manifest["dataset_version"] == "1.0.0"
    assert _original_question(dataset_path, "Q0041") != _original_question(archive / "rag_eval_llm_adjudicated_gold_115_v1.0.0.json", "Q0041")
    assert result["dataset_sha256"] == active_manifest["files"]["clean_dataset"]["sha256"]
    assert "Question-Reference Rewrite v1.1.0" in readme.read_text(encoding="utf-8")


def test_prepare_publication_blocks_unresolved(tmp_path):
    run_dir, dataset_path, manifest_path = _run_all_pass(tmp_path)
    states_path = run_dir / "case-states.jsonl"
    lines = [json.loads(line) for line in states_path.read_text(encoding="utf-8").splitlines()]
    for line in reversed(lines):
        if line.get("case_id") == "Q0001":
            line["status"] = "unresolved"
            line["final_question_zh"] = None
            break
    states_path.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in lines), encoding="utf-8")
    manifest = json.loads((run_dir / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["unresolved_count"] = 1
    (run_dir / "run-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    check = prepare_publication_check(run_dir, dataset_path, manifest_path, archive_dir=tmp_path / "archive")
    assert check.can_publish is False
    with pytest.raises(PublicationError, match="preconditions failed"):
        publish(run_dir, dataset_path, manifest_path, archive_dir=tmp_path / "archive")


def test_unknown_existing_archive_blocks_publication(tmp_path):
    run_dir, dataset_path, manifest_path = _run_all_pass(tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "question_reference_run_manifest.json").write_text(
        json.dumps({"run_id": "other_run", "dataset_sha256": "x" * 64, "manifest_sha256": "y" * 64}),
        encoding="utf-8",
    )

    check = prepare_publication_check(run_dir, dataset_path, manifest_path, archive_dir=archive)
    assert check.archive_ready is False
    assert check.can_publish is False
    with pytest.raises(PublicationError):
        publish(run_dir, dataset_path, manifest_path, archive_dir=archive)


def test_manifest_replace_failure_rolls_back_to_v100(tmp_path, monkeypatch):
    run_dir, dataset_path, manifest_path = _run_all_pass(tmp_path)
    original_question = _original_question(dataset_path, "Q0041")
    original_manifest_text = manifest_path.read_text(encoding="utf-8")
    archive = tmp_path / "archive"
    real_replace = __import__("os").replace

    def failing_replace(source, target):
        if Path(target) == manifest_path:
            raise OSError("simulated manifest replace failure")
        return real_replace(source, target)

    monkeypatch.setattr("evaluation.question_reference.publish.os.replace", failing_replace)
    with pytest.raises(PublicationError, match="rolled back"):
        publish(run_dir, dataset_path, manifest_path, archive_dir=archive)

    assert _original_question(dataset_path, "Q0041") == original_question
    assert manifest_path.read_text(encoding="utf-8") == original_manifest_text
    run_manifest = json.loads((run_dir / "run-manifest.json").read_text(encoding="utf-8"))
    assert run_manifest["status"] == "publication_failed"

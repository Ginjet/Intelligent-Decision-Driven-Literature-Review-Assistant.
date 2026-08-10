"""Offline publication guards, archiving, and atomic v1.1.0 release."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
from typing import Any

from .contracts import PublicationCheck, RunManifest
from .dataset import (
    apply_question_changes,
    dataset_statistics,
    deep_diff_question_only,
    load_dataset,
    load_manifest,
    sha256_file,
)
from .workflow import RunStore


DEFAULT_ARCHIVE_STAGE = "reference/test/archive/07_question_reference_rewrite_v1_1_0/"
REPRESENTATIVE_CASE_IDS = frozenset({"Q0041", "Q0046", "Q0047", "Q0050", "Q0073"})


class PublicationError(RuntimeError):
    """Raised when a publication precondition or atomic step fails."""


def _canonical_question_changes(states: dict[str, Any]) -> dict[str, str]:
    return {
        item.case_id: item.final_question_zh
        for item in states.values()
        if item.status == "passed" and item.final_question_zh is not None
    }


def _load_run(run_dir: str | Path) -> tuple[RunManifest, dict[str, Any]]:
    store = RunStore(run_dir)
    manifest = store.load_manifest()
    states = store.load_case_states()
    by_id = {item.case_id: item for item in states.values()}
    return manifest, by_id


def _representative_check(
    states: dict[str, Any],
    original: dict[str, Any],
    candidate: dict[str, Any],
) -> tuple[bool, list[dict[str, Any]]]:
    original_by_id = {str(item.get("id")): item for item in original.get("test_cases", [])}
    candidate_by_id = {str(item.get("id")): item for item in candidate.get("test_cases", [])}
    checks: list[dict[str, Any]] = []
    ok = True
    for case_id in sorted(REPRESENTATIVE_CASE_IDS):
        state = states.get(case_id)
        original_question = original_by_id.get(case_id, {}).get("input", {}).get("question_zh")
        candidate_question = candidate_by_id.get(case_id, {}).get("input", {}).get("question_zh")
        passed = state is not None and state.status == "passed"
        changed = bool(original_question) and candidate_question != original_question
        checks.append({"case_id": case_id, "passed": passed, "question_changed": changed})
        if not passed or not changed:
            ok = False
    return ok, checks


def _archive_ready(archive_dir: Path, run_id: str, dataset_sha256: str, manifest_sha256: str) -> bool:
    if not archive_dir.exists():
        return True
    existing_manifest = archive_dir / "question_reference_run_manifest.json"
    if not existing_manifest.exists():
        return False
    try:
        value = json.loads(existing_manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return (
        value.get("run_id") == run_id
        and value.get("dataset_sha256") == dataset_sha256
        and value.get("manifest_sha256") == manifest_sha256
    )


def prepare_publication_check(
    run_dir: str | Path,
    active_dataset_path: str | Path,
    active_manifest_path: str | Path,
    *,
    archive_dir: str | Path | None = None,
) -> PublicationCheck:
    manifest, states = _load_run(run_dir)
    active_dataset, active_dataset_sha256 = load_dataset(active_dataset_path)
    active_manifest, active_manifest_sha256 = load_manifest(active_manifest_path)
    changes = _canonical_question_changes(states)
    candidate = apply_question_changes(active_dataset, changes)
    only_question_zh, _expected, forbidden = deep_diff_question_only(active_dataset, candidate)
    original_stats = dataset_statistics(active_dataset)
    candidate_stats = dataset_statistics(candidate)
    representative_ok, representative_checks = _representative_check(states, active_dataset, candidate)
    archive = Path(archive_dir or DEFAULT_ARCHIVE_STAGE)
    archive_ok = _archive_ready(archive, manifest.run_id, manifest.dataset_sha256, manifest.manifest_sha256)
    passed_count = sum(1 for item in states.values() if item.status == "passed")
    unresolved_count = sum(1 for item in states.values() if item.status == "unresolved")
    checks = [
        {"name": "all_cases_passed", "ok": passed_count == manifest.case_count and unresolved_count == 0},
        {"name": "active_dataset_hash_matches_run", "ok": active_dataset_sha256 == manifest.dataset_sha256},
        {"name": "active_manifest_hash_matches_run", "ok": active_manifest_sha256 == manifest.manifest_sha256},
        {"name": "only_question_zh_changed", "ok": only_question_zh and not forbidden},
        {"name": "case_order_preserved", "ok": original_stats["case_ids"] == candidate_stats["case_ids"]},
        {"name": "answerability_statistics_preserved", "ok": original_stats["answerability"] == candidate_stats["answerability"]},
        {"name": "representative_cases_passed_and_changed", "ok": representative_ok, "details": representative_checks},
        {"name": "archive_ready", "ok": archive_ok, "path": str(archive)},
    ]
    can_publish = all(item["ok"] for item in checks)
    candidate_path = Path(run_dir) / "candidate-dataset.json"
    candidate_manifest_path = Path(run_dir) / "candidate-manifest.json"
    return PublicationCheck(
        run_id=manifest.run_id,
        can_publish=can_publish,
        passed_count=passed_count,
        unresolved_count=unresolved_count,
        active_dataset_sha256=active_dataset_sha256,
        active_manifest_sha256=active_manifest_sha256,
        candidate_dataset_sha256=sha256_file(candidate_path) if candidate_path.exists() else "",
        candidate_manifest_sha256=sha256_file(candidate_manifest_path) if candidate_manifest_path.exists() else "",
        only_question_zh_changed=only_question_zh,
        case_order_preserved=original_stats["case_ids"] == candidate_stats["case_ids"],
        answerability_statistics_preserved=original_stats["answerability"] == candidate_stats["answerability"],
        representative_cases_passed=representative_ok,
        archive_ready=archive_ok,
        checks=checks,
    )


def _copy_artifact(source: Path, target: Path) -> None:
    shutil.copy2(source, target)


def _v110_manifest(
    active_manifest: dict[str, Any],
    *,
    candidate_dataset_sha256: str,
    candidate_manifest_sha256: str,
    run_manifest: RunManifest,
    archive_dir: Path,
) -> dict[str, Any]:
    value = copy.deepcopy(active_manifest)
    value["dataset_version"] = "1.1.0"
    files = dict(value.get("files", {}))
    clean = dict(files.get("clean_dataset", {}))
    clean["sha256"] = candidate_dataset_sha256
    files["clean_dataset"] = clean
    files["question_reference_v1_1_0_archive"] = {
        "path": str(archive_dir / "rag_eval_llm_adjudicated_gold_115_v1.0.0.json"),
        "sha256": run_manifest.dataset_sha256,
    }
    files["question_reference_v1_1_0_manifest_archive"] = {
        "path": str(archive_dir / "rag_eval_llm_adjudicated_gold_115_manifest_v1.0.0.json"),
        "sha256": run_manifest.manifest_sha256,
    }
    files["question_reference_candidate_manifest"] = {
        "path": str(archive_dir / "question_reference_candidate_manifest.json"),
        "sha256": candidate_manifest_sha256,
    }
    value["files"] = files
    value["question_reference_provenance"] = {
        "run_id": run_manifest.run_id,
        "git_revision": run_manifest.git_revision,
        "git_branch": run_manifest.git_branch,
        "profile_name": run_manifest.profile_name,
        "model": run_manifest.profile.get("model"),
        "prompt_version": run_manifest.prompt_version,
        "prompt_hashes": run_manifest.prompt_hashes,
        "dataset_version_before": "1.0.0",
        "dataset_version_after": "1.1.0",
        "dataset_sha256_before": run_manifest.dataset_sha256,
        "dataset_sha256_after": candidate_dataset_sha256,
        "archive_stage": str(archive_dir),
        "editable_field_only": "input.question_zh",
    }
    return value


def _write_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def publish(
    run_dir: str | Path,
    active_dataset_path: str | Path,
    active_manifest_path: str | Path,
    *,
    archive_dir: str | Path | None = None,
    readme_path: str | Path | None = None,
) -> dict[str, Any]:
    check = prepare_publication_check(
        run_dir,
        active_dataset_path,
        active_manifest_path,
        archive_dir=archive_dir,
    )
    if not check.can_publish:
        raise PublicationError("publication preconditions failed: " + json.dumps(check.checks, ensure_ascii=False))
    manifest, states = _load_run(run_dir)
    active_dataset, _active_dataset_sha256 = load_dataset(active_dataset_path)
    active_manifest, _active_manifest_sha256 = load_manifest(active_manifest_path)
    archive = Path(archive_dir or DEFAULT_ARCHIVE_STAGE)
    run_store = RunStore(run_dir)
    archive.mkdir(parents=True, exist_ok=True)

    archived_dataset = archive / "rag_eval_llm_adjudicated_gold_115_v1.0.0.json"
    archived_manifest = archive / "rag_eval_llm_adjudicated_gold_115_manifest_v1.0.0.json"
    _copy_artifact(Path(active_dataset_path), archived_dataset)
    _copy_artifact(Path(active_manifest_path), archived_manifest)
    if sha256_file(archived_dataset) != manifest.dataset_sha256:
        raise PublicationError("archived dataset hash mismatch")
    if sha256_file(archived_manifest) != manifest.manifest_sha256:
        raise PublicationError("archived manifest hash mismatch")

    _copy_artifact(run_store.manifest_path, archive / "question_reference_run_manifest.json")
    _copy_artifact(run_store.case_states_path, archive / "question_reference_case_states.jsonl")
    _copy_artifact(run_store.rewrite_attempts_path, archive / "question_reference_rewrite_attempts.jsonl")
    _copy_artifact(run_store.validation_attempts_path, archive / "question_reference_validation_attempts.jsonl")
    _copy_artifact(run_store.run_dir / "changes.json", archive / "question_reference_changes.json")
    _copy_artifact(run_store.run_dir / "audit-findings.json", archive / "question_reference_audit_findings.json")
    _copy_artifact(run_store.run_dir / "publication-check.json", archive / "question_reference_publication_check.json")
    _copy_artifact(run_store.run_dir / "candidate-dataset.json", archive / "question_reference_candidate_dataset.json")
    _copy_artifact(run_store.run_dir / "candidate-manifest.json", archive / "question_reference_candidate_manifest.json")

    changes = _canonical_question_changes(states)
    candidate = apply_question_changes(active_dataset, changes)
    _write_atomic(run_store.run_dir / "candidate-dataset.json", candidate)
    candidate_dataset_sha256 = sha256_file(run_store.run_dir / "candidate-dataset.json")
    v110_manifest = _v110_manifest(
        active_manifest,
        candidate_dataset_sha256=candidate_dataset_sha256,
        candidate_manifest_sha256=sha256_file(run_store.run_dir / "candidate-manifest.json"),
        run_manifest=manifest,
        archive_dir=archive,
    )
    _write_atomic(run_store.run_dir / "candidate-manifest.json", v110_manifest)
    candidate_manifest_sha256 = sha256_file(run_store.run_dir / "candidate-manifest.json")

    dataset_tmp = Path(active_dataset_path).with_suffix(".json.tmp")
    manifest_tmp = Path(active_manifest_path).with_suffix(".json.tmp")
    dataset_tmp.write_text(
        json.dumps(candidate, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    manifest_tmp.write_text(
        json.dumps(v110_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        os.replace(dataset_tmp, active_dataset_path)
        os.replace(manifest_tmp, active_manifest_path)
    except Exception as exc:
        shutil.copy2(archived_dataset, active_dataset_path)
        shutil.copy2(archived_manifest, active_manifest_path)
        failed_manifest = manifest.model_copy(update={"status": "publication_failed"})
        run_store.write_manifest(failed_manifest)
        raise PublicationError(f"publication replace failed and was rolled back: {exc}") from exc

    final_dataset_sha256 = sha256_file(active_dataset_path)
    final_manifest_sha256 = sha256_file(active_manifest_path)
    if final_dataset_sha256 != candidate_dataset_sha256 or final_manifest_sha256 != candidate_manifest_sha256:
        shutil.copy2(archived_dataset, active_dataset_path)
        shutil.copy2(archived_manifest, active_manifest_path)
        raise PublicationError("post-publication hash verification failed; rolled back to v1.0.0")
    _write_atomic(run_store.run_dir / "publication-check.json", check.model_dump(mode="json"))
    if readme_path is not None:
        _update_readme(Path(readme_path), manifest, archive)
    return {
        "run_id": manifest.run_id,
        "dataset_sha256": final_dataset_sha256,
        "manifest_sha256": final_manifest_sha256,
        "archive_stage": str(archive),
    }


def _update_readme(path: Path, manifest: RunManifest, archive: Path) -> None:
    text = path.read_text(encoding="utf-8")
    replacements = {
        "clean 115-case v1.0.0 test set": "clean 115-case v1.1.0 test set",
        "v1.0.0": "v1.1.0",
        "writes v1.0.0 plus its manifest": "writes v1.1.0 plus its manifest",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    archive_section = f"""
## Question-Reference Rewrite v1.1.0

- Run ID: `{manifest.run_id}`
- Prompt: `{manifest.prompt_version}`
- Profile: `{manifest.profile_name}` ({manifest.profile.get("model", "")})
- Only `test_cases[].input.question_zh` may differ from v1.0.0.
- Archive stage: `{archive}`
"""
    if "Question-Reference Rewrite v1.1.0" not in text:
        text += archive_section
    path.write_text(text, encoding="utf-8")


__all__ = [
    "DEFAULT_ARCHIVE_STAGE",
    "PublicationError",
    "REPRESENTATIVE_CASE_IDS",
    "prepare_publication_check",
    "publish",
]

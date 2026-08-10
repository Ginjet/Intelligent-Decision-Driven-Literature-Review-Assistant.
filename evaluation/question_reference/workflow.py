"""Sequential, resumable two-stage question-reference state machine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import threading
from typing import Any

from pydantic import ValidationError

from .contracts import (
    CaseState,
    QuestionReferenceInput,
    RewriteAttempt,
    RewriteDecision,
    RunManifest,
    ValidationAttempt,
    ValidationDecision,
    ValidationIssue,
    utc_now,
)
from .dataset import (
    apply_question_changes,
    dataset_statistics,
    deep_diff_question_only,
    sha256_file,
)
from .provider import profile_fingerprint, profile_snapshot


class WorkflowError(ValueError):
    """Raised when a run cannot resume or safely continue."""


def _git_revision() -> tuple[str, str]:
    try:
        revision = (
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            .stdout.strip()
        )
        branch = (
            subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            .stdout.strip()
        )
        return revision, branch
    except (OSError, subprocess.SubprocessError):
        return "unknown", "unknown"


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _read_jsonl(path: Path, model: type) -> list[Any]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    values: list[Any] = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            values.append(model.model_validate(raw))
        except (json.JSONDecodeError, ValidationError):
            if index == len(lines) - 1:
                continue
            raise WorkflowError(f"corrupted JSONL artifact {path} at line {index + 1}")
    return values


class RunStore:
    def __init__(self, run_dir: str | Path):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.manifest_path = self.run_dir / "run-manifest.json"
        self.case_states_path = self.run_dir / "case-states.jsonl"
        self.rewrite_attempts_path = self.run_dir / "rewrite-attempts.jsonl"
        self.validation_attempts_path = self.run_dir / "validation-attempts.jsonl"

    def write_manifest(self, manifest: RunManifest) -> None:
        with self._lock:
            _write_json_atomic(self.manifest_path, manifest.model_dump(mode="json"))

    def load_manifest(self) -> RunManifest:
        if not self.manifest_path.exists():
            raise WorkflowError("run manifest is missing; cannot resume")
        try:
            return RunManifest.model_validate(json.loads(self.manifest_path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise WorkflowError("run manifest is invalid") from exc

    def append_case_state(self, state: CaseState) -> None:
        with self._lock:
            with self.case_states_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(state.model_dump(mode="json"), ensure_ascii=False) + "\n")
                handle.flush()

    def load_case_states(self) -> dict[str, CaseState]:
        values = _read_jsonl(self.case_states_path, CaseState)
        by_id: dict[str, CaseState] = {}
        for state in values:
            by_id[state.case_id] = state
        return by_id

    def append_rewrite_attempt(self, attempt: RewriteAttempt) -> None:
        with self._lock:
            with self.rewrite_attempts_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(attempt.model_dump(mode="json"), ensure_ascii=False) + "\n")
                handle.flush()

    def append_validation_attempt(self, attempt: ValidationAttempt) -> None:
        with self._lock:
            with self.validation_attempts_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(attempt.model_dump(mode="json"), ensure_ascii=False) + "\n")
                handle.flush()

    def write_artifact(self, name: str, value: object) -> None:
        _write_json_atomic(self.run_dir / name, value)


class QuestionReferenceWorkflow:
    def __init__(
        self,
        *,
        run_id: str,
        run_dir: str | Path,
        provider: Any,
        dataset: Mapping[str, Any],
        manifest: Mapping[str, Any],
        inputs: Sequence[QuestionReferenceInput],
        dataset_sha256: str,
        manifest_sha256: str,
        profile_name: str,
        profile: Any,
        prompt_version: str,
        prompt_hashes: Mapping[str, str],
    ):
        self.run_id = run_id
        self.store = RunStore(run_dir)
        self.provider = provider
        self.dataset = dataset
        self.manifest = manifest
        self.inputs = list(inputs)
        self.inputs_by_id = {item.case_id: item for item in self.inputs}
        self.dataset_sha256 = dataset_sha256
        self.manifest_sha256 = manifest_sha256
        self.profile_name = profile_name
        self.profile = profile
        self.profile_fingerprint_value = profile_fingerprint(profile)
        self.profile_snapshot_value = profile_snapshot(profile, profile_name=profile_name)
        self.prompt_version = prompt_version
        self.prompt_hashes = dict(prompt_hashes)

    def _manifest(self) -> RunManifest:
        revision, branch = _git_revision()
        return RunManifest(
            run_id=self.run_id,
            dataset_path=str(self.store.run_dir),
            manifest_path=str(self.store.run_dir),
            dataset_sha256=self.dataset_sha256,
            manifest_sha256=self.manifest_sha256,
            git_revision=revision,
            git_branch=branch,
            profile_name=self.profile_name,
            profile_fingerprint=self.profile_fingerprint_value,
            profile=self.profile_snapshot_value,
            prompt_version=self.prompt_version,
            prompt_hashes=self.prompt_hashes,
            case_count=len(self.inputs),
        )

    def ensure_new_run(self) -> RunManifest:
        if self.store.manifest_path.exists():
            raise WorkflowError("run directory already has a manifest; resume with the same run")
        manifest = self._manifest()
        self.store.write_manifest(manifest)
        return manifest

    def load_running_manifest(self) -> RunManifest:
        manifest = self.store.load_manifest()
        if manifest.dataset_sha256 != self.dataset_sha256:
            raise WorkflowError("dataset hash changed; refusing to mix checkpoints")
        if manifest.manifest_sha256 != self.manifest_sha256:
            raise WorkflowError("manifest hash changed; refusing to mix checkpoints")
        if manifest.prompt_version != self.prompt_version:
            raise WorkflowError("prompt version changed; refusing to mix checkpoints")
        if manifest.prompt_hashes != self.prompt_hashes:
            raise WorkflowError("prompt hashes changed; refusing to mix checkpoints")
        if manifest.profile_fingerprint != self.profile_fingerprint_value:
            raise WorkflowError("profile fingerprint changed; refusing to mix checkpoints")
        return manifest

    def preflight(self) -> dict[str, Any]:
        first = self.inputs[0]
        reply = self.provider.rewrite(
            question_input=first,
            previous_issues=None,
            prompt_version=self.prompt_version,
        )
        try:
            decision = RewriteDecision.model_validate(reply.parsed)
        except (TypeError, ValidationError) as exc:
            raise WorkflowError("preflight structured rewrite output could not be parsed") from exc
        return {
            "profile": self.profile_name,
            "model": self.profile.model,
            "input_hash_matched": True,
            "case_count": len(self.inputs),
            "preflight_case_id": first.case_id,
            "preflight_decision": decision.decision,
            "request_id": getattr(reply, "request_id", None),
        }

    def run(
        self,
        *,
        case_ids: Sequence[str] | None = None,
        retry_unresolved: bool = False,
        workers: int = 1,
    ) -> dict[str, Any]:
        manifest = self.load_running_manifest()
        states = self.store.load_case_states()
        selected = [item.case_id for item in self.inputs]
        if case_ids:
            requested = set(case_ids)
            selected = [case_id for case_id in selected if case_id in requested]
        results: dict[str, str] = {}
        worker_errors: dict[str, str] = {}

        def process_one(case_id: str) -> tuple[str, CaseState, str | None]:
            state = states.get(case_id, CaseState(case_id=case_id))
            if state.status == "passed":
                return case_id, state, None
            if state.status == "unresolved" and not retry_unresolved:
                return case_id, state, None
            if state.attempt_count >= 3:
                state = state.model_copy(update={"status": "unresolved", "updated_at": utc_now()})
                self.store.append_case_state(state)
                return case_id, state, None
            try:
                final_state = self._run_case(case_id, state)
                return case_id, final_state, None
            except Exception as exc:
                return case_id, state, _safe_error(exc)

        try:
            max_workers = len(selected) if workers <= 0 else min(workers, len(selected))
            max_workers = max(1, max_workers)
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(process_one, case_id) for case_id in selected]
                for future in as_completed(futures):
                    case_id, state, error = future.result()
                    states[case_id] = state
                    results[case_id] = state.status
                    if error is not None:
                        worker_errors[case_id] = error
            status = "interrupted" if worker_errors else "completed"
            manifest = manifest.model_copy(
                update={
                    "status": status,
                    "finished_at": utc_now(),
                    "passed_count": sum(1 for item in states.values() if item.status == "passed"),
                    "unresolved_count": sum(1 for item in states.values() if item.status == "unresolved"),
                    "retryable_count": sum(1 for item in states.values() if item.status == "retryable_rewrite"),
                }
            )
            self.store.write_manifest(manifest)
            self.write_artifacts(states)
        except KeyboardInterrupt:
            manifest = manifest.model_copy(
                update={"status": "interrupted", "finished_at": utc_now()}
            )
            self.store.write_manifest(manifest)
            raise
        return {
            "run_id": self.run_id,
            "results": results,
            "worker_errors": worker_errors,
            "manifest": manifest.model_dump(mode="json"),
        }

    def _run_case(self, case_id: str, state: CaseState) -> CaseState:
        while True:
            if state.status in {"pending_audit", "retryable_rewrite"}:
                state = self._audit_case(case_id, state)
                self.store.append_case_state(state)
            if state.status == "pending_validation":
                state = self._validate_case(case_id, state)
                self.store.append_case_state(state)
            if state.status in {"passed", "unresolved"}:
                return state
            if state.status == "retryable_rewrite" and state.attempt_count >= 3:
                state = state.model_copy(update={"status": "unresolved", "updated_at": utc_now()})
                self.store.append_case_state(state)
                return state
            if state.status not in {"pending_audit", "retryable_rewrite", "pending_validation"}:
                return state

    def _previous_issues(self, state: CaseState) -> list[ValidationIssue]:
        validation = state.latest_validation
        if validation is None:
            return []
        return list(validation.issues)

    def _audit_case(self, case_id: str, state: CaseState) -> CaseState:
        question_input = self.inputs_by_id[case_id]
        previous_issues = self._previous_issues(state)
        attempt_number = state.attempt_count + 1
        try:
            reply = self.provider.rewrite(
                question_input=question_input,
                previous_issues=previous_issues,
                prompt_version=self.prompt_version,
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            attempt = RewriteAttempt(
                attempt_id=f"rw_{case_id}_{attempt_number:02d}",
                case_id=case_id,
                attempt_number=attempt_number,
                status="provider_failed",
                previous_issues=previous_issues,
                error_summary=_safe_error(exc),
            )
            self.store.append_rewrite_attempt(attempt)
            raise WorkflowError(f"provider failed for {case_id}") from exc

        next_state = state.model_copy(
            update={
                "attempt_count": attempt_number,
                "updated_at": utc_now(),
            }
        )
        try:
            decision = RewriteDecision.model_validate(reply.parsed)
            if decision.case_id != case_id:
                raise ValidationError.from_exception_data(
                    "case_id",
                    [{"type": "value_error", "loc": ("case_id",), "msg": "case_id mismatch"}],
                )
            self._validate_decision_against_input(decision, question_input)
        except (TypeError, ValidationError) as exc:
            attempt = RewriteAttempt(
                attempt_id=f"rw_{case_id}_{attempt_number:02d}",
                case_id=case_id,
                attempt_number=attempt_number,
                status="parse_failed",
                previous_issues=previous_issues,
                request_id=getattr(reply, "request_id", None),
                usage=dict(getattr(reply, "usage", {}) or {}),
                error_summary=_safe_error(exc),
            )
            self.store.append_rewrite_attempt(attempt)
            if attempt_number >= 3:
                return next_state.model_copy(update={"status": "unresolved", "updated_at": utc_now()})
            return next_state.model_copy(update={"status": "pending_audit", "updated_at": utc_now()})

        self.store.append_rewrite_attempt(
            RewriteAttempt(
                attempt_id=f"rw_{case_id}_{attempt_number:02d}",
                case_id=case_id,
                attempt_number=attempt_number,
                status="recorded",
                decision=decision,
                previous_issues=previous_issues,
                request_id=getattr(reply, "request_id", None),
                usage=dict(getattr(reply, "usage", {}) or {}),
            )
        )
        status = "unresolved" if decision.decision == "unresolved" else "pending_validation"
        return next_state.model_copy(
            update={"status": status, "latest_decision": decision, "updated_at": utc_now()}
        )

    def _validate_case(self, case_id: str, state: CaseState) -> CaseState:
        question_input = self.inputs_by_id[case_id]
        decision = state.latest_decision
        if decision is None:
            raise WorkflowError(f"{case_id} is pending validation without a decision")
        candidate = (
            question_input.original_question_zh
            if decision.decision == "unchanged"
            else decision.candidate_question_zh
        )
        if not candidate or not candidate.strip():
            raise WorkflowError(f"{case_id} has an unusable candidate")
        try:
            reply = self.provider.validate(
                question_input=question_input,
                candidate_question_zh=candidate,
                decision=decision.decision,
                reason=decision.reason,
                referent_changes=[item.model_dump(mode="json") for item in decision.referent_changes],
                prompt_version=self.prompt_version,
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            attempt = ValidationAttempt(
                attempt_id=f"va_{case_id}_{state.attempt_count:02d}",
                case_id=case_id,
                attempt_number=state.attempt_count,
                status="provider_failed",
                candidate_question_zh=candidate,
                error_summary=_safe_error(exc),
            )
            self.store.append_validation_attempt(attempt)
            raise WorkflowError(f"provider failed for {case_id} validation") from exc

        try:
            validation = ValidationDecision.model_validate(reply.parsed)
            if validation.case_id != case_id:
                raise ValidationError.from_exception_data(
                    "case_id",
                    [{"type": "value_error", "loc": ("case_id",), "msg": "case_id mismatch"}],
                )
        except (TypeError, ValidationError) as exc:
            self.store.append_validation_attempt(
                ValidationAttempt(
                    attempt_id=f"va_{case_id}_{state.attempt_count:02d}",
                    case_id=case_id,
                    attempt_number=state.attempt_count,
                    status="parse_failed",
                    candidate_question_zh=candidate,
                    request_id=getattr(reply, "request_id", None),
                    usage=dict(getattr(reply, "usage", {}) or {}),
                    error_summary=_safe_error(exc),
                )
            )
            return self._validation_failure(
                state,
                ValidationDecision(
                    case_id=case_id,
                    verdict="fail",
                    checks={
                        "self_contained": True,
                        "target_alignment": True,
                        "semantic_equivalence": True,
                        "answerability_preserved": True,
                        "no_answer_leakage": True,
                        "referent_only_edit": False,
                    },
                    issues=[
                        ValidationIssue(
                            code="validation_unparseable",
                            message="The validation output could not be parsed.",
                            rewrite_guidance="Produce the candidate again with a strict validation-compatible edit.",
                        )
                    ],
                ),
            )

        self.store.append_validation_attempt(
            ValidationAttempt(
                attempt_id=f"va_{case_id}_{state.attempt_count:02d}",
                case_id=case_id,
                attempt_number=state.attempt_count,
                status="recorded",
                candidate_question_zh=candidate,
                validation=validation,
                request_id=getattr(reply, "request_id", None),
                usage=dict(getattr(reply, "usage", {}) or {}),
            )
        )
        if validation.verdict == "pass":
            return state.model_copy(
                update={
                    "status": "passed",
                    "final_question_zh": candidate,
                    "latest_validation": validation,
                    "updated_at": utc_now(),
                }
            )
        if validation.verdict == "unresolved":
            return state.model_copy(update={"status": "unresolved", "latest_validation": validation, "updated_at": utc_now()})
        return self._validation_failure(state, validation)

    def _validation_failure(self, state: CaseState, validation: ValidationDecision) -> CaseState:
        next_state = state.model_copy(update={"latest_validation": validation, "updated_at": utc_now()})
        if state.attempt_count >= 3:
            return next_state.model_copy(update={"status": "unresolved"})
        return next_state.model_copy(update={"status": "retryable_rewrite"})

    @staticmethod
    def _validate_decision_against_input(
        decision: RewriteDecision,
        question_input: QuestionReferenceInput,
    ) -> None:
        if decision.decision == "unchanged":
            return
        if decision.decision == "rewrite_referent":
            if decision.candidate_question_zh == question_input.original_question_zh:
                raise ValidationError.from_exception_data(
                    "candidate_question_zh",
                    [{"type": "value_error", "loc": ("candidate_question_zh",), "msg": "rewrite must differ from the original"}],
                )

    def status(self) -> dict[str, Any]:
        states = self.store.load_case_states()
        return {
            "run_id": self.run_id,
            "case_count": len(self.inputs),
            "passed": sum(1 for item in states.values() if item.status == "passed"),
            "retryable_rewrite": sum(1 for item in states.values() if item.status == "retryable_rewrite"),
            "pending_audit": sum(1 for item in states.values() if item.status == "pending_audit"),
            "pending_validation": sum(1 for item in states.values() if item.status == "pending_validation"),
            "unresolved": sum(1 for item in states.values() if item.status == "unresolved"),
            "cases": [item.model_dump(mode="json") for item in sorted(states.values(), key=lambda item: item.case_id)],
        }

    def write_artifacts(self, states: Mapping[str, CaseState]) -> None:
        unresolved = [
            item.model_dump(mode="json")
            for item in states.values()
            if item.status == "unresolved"
        ]
        self.store.write_artifact("unresolved.json", unresolved)
        audit_findings: list[dict[str, Any]] = []
        for state in states.values():
            if state.latest_decision is not None:
                for finding in state.latest_decision.audit_findings:
                    audit_findings.append({"case_id": state.case_id, "finding": finding})
        self.store.write_artifact("audit-findings.json", audit_findings)

        change_records: list[dict[str, Any]] = []
        for state in states.values():
            if state.status != "passed" or state.final_question_zh is None:
                continue
            question_input = self.inputs_by_id[state.case_id]
            change_records.append(
                {
                    "case_id": state.case_id,
                    "original_question_zh": question_input.original_question_zh,
                    "final_question_zh": state.final_question_zh,
                    "decision": state.latest_decision.decision if state.latest_decision else None,
                    "target_paper_ids": question_input.target_paper_ids,
                    "attempt_count": state.attempt_count,
                    "validation_verdict": state.latest_validation.verdict if state.latest_validation else None,
                }
            )
        self.store.write_artifact("changes.json", change_records)

        changes = {
            item.case_id: item.final_question_zh
            for item in states.values()
            if item.status == "passed" and item.final_question_zh is not None
        }
        candidate = apply_question_changes(self.dataset, changes)
        self.store.write_artifact("candidate-dataset.json", candidate)
        candidate_dataset_sha256 = sha256_file(self.store.run_dir / "candidate-dataset.json")
        candidate_manifest = self._candidate_manifest(candidate_dataset_sha256)
        self.store.write_artifact("candidate-manifest.json", candidate_manifest)
        candidate_manifest_sha256 = sha256_file(self.store.run_dir / "candidate-manifest.json")
        only_question_zh, expected_changes, forbidden = deep_diff_question_only(self.dataset, candidate)
        original_stats = dataset_statistics(self.dataset)
        candidate_stats = dataset_statistics(candidate)
        self.store.write_artifact(
            "publication-check.json",
            {
                "run_id": self.run_id,
                "passed_count": len(changes),
                "unresolved_count": len(unresolved),
                "can_publish": len(changes) == len(self.inputs) and not unresolved and only_question_zh,
                "only_question_zh_changed": only_question_zh,
                "expected_changes": expected_changes,
                "forbidden_paths": forbidden,
                "case_order_preserved": original_stats["case_ids"] == candidate_stats["case_ids"],
                "answerability_statistics_preserved": original_stats["answerability"] == candidate_stats["answerability"],
                "candidate_dataset_sha256": candidate_dataset_sha256,
                "candidate_manifest_sha256": candidate_manifest_sha256,
            },
        )

    def _candidate_manifest(self, candidate_dataset_sha256: str) -> dict[str, Any]:
        value = copy.deepcopy(dict(self.manifest))
        value["dataset_version"] = "1.1.0"
        files = value.get("files", {})
        if not isinstance(files, dict):
            files = {}
        clean = dict(files.get("clean_dataset", {}))
        clean["sha256"] = candidate_dataset_sha256
        files["clean_dataset"] = clean
        value["files"] = files
        value["question_reference_provenance"] = {
            "run_id": self.run_id,
            "prompt_version": self.prompt_version,
            "prompt_hashes": self.prompt_hashes,
            "profile_name": self.profile_name,
            "model": self.profile.model,
            "dataset_sha256_before": self.dataset_sha256,
            "dataset_sha256_after": candidate_dataset_sha256,
            "archive_stage": "archive/07_question_reference_rewrite_v1_1_0/",
        }
        return value


def _safe_error(error: BaseException) -> str:
    message = str(error)
    lowered = message.casefold()
    for marker in ("api_key", "secret", "authorization", "bearer ", "sk-"):
        if marker in lowered:
            return f"{type(error).__name__} (redacted)"
    return f"{type(error).__name__}: {message[:300]}"


__all__ = [
    "QuestionReferenceWorkflow",
    "RunStore",
    "WorkflowError",
    "_git_revision",
]

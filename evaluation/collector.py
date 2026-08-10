"""Serial case collection against the isolated Agent Gateway.

Executes one case at a time (respecting the Gateway's single-active-turn
constraint), creates a new conversation per case, sets the full corpus scope,
submits the question, polls to a stable terminal state, and appends immutable
JSONL records.  Resume/fill semantics: only ``completed`` cases are skipped;
failure and evidence-unavailable records are re-collected so a re-run of the
same run identity completes every unfinished case without touching successful
answers.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .checkpoint_projection import CheckpointProjector
from .dataset import (
    CaseInput,
    CollectedCase,
    FailureEnvelope,
    RunManifest,
    utc_now,
)
from .gateway_client import GatewayClient, GatewayClientError, derive_command_id, extract_turn_record


def _load_manifest(run_dir: str | Path) -> RunManifest:
    path = Path(run_dir) / "run_manifest.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read run manifest: {path}") from exc
    return RunManifest.model_validate(value)


def _existing_completed_cases(cases_path: Path) -> dict[str, CollectedCase]:
    """Completed records keyed by case_id (last record wins).

    Only ``record_status == "completed"`` counts as done on resume.  Failures
    and evidence-unavailable records are deliberately NOT returned so the fill
    pass re-collects them; appended records supersede the stale lines because
    every consumer takes the last record per case_id.
    """
    records: dict[str, CollectedCase] = {}
    if not cases_path.is_file():
        return records
    for line in cases_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = CollectedCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            continue
        if record.record_status == "completed":
            records[record.case_id] = record
    return records


def _append_case(cases_path: Path, case: CollectedCase) -> None:
    cases_path.parent.mkdir(parents=True, exist_ok=True)
    with cases_path.open("a", encoding="utf-8") as stream:
        stream.write(case.model_dump_json() + "\n")


def _failure_record(case: CaseInput, *, code: str, message: str, record_status: str) -> CollectedCase:
    return CollectedCase(
        case_id=case.case_id,
        question_zh=case.question_zh,
        conversation_id="",
        turn_id="",
        attempt_id="",
        gateway_status="error",
        record_status=record_status,
        error_code=code,
        error_message=message[:1000],
    )


class Collector:
    """Runs serial case collection and writes append-only cases.jsonl."""

    def __init__(
        self,
        client: GatewayClient,
        *,
        agent_db_path: str | Path | None = None,
        case_timeout_seconds: float = 600,
        poll_interval_seconds: float = 2.0,
    ):
        self.client = client
        self.agent_db_path = Path(agent_db_path) if agent_db_path else None
        self.case_timeout_seconds = case_timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds

    def collect_case(
        self,
        case: CaseInput,
        *,
        run_id: str,
        scope_doc_ids: Sequence[str],
        title: str = "Ragas evaluation case",
    ) -> CollectedCase:
        conversation_id = ""
        turn_id = ""
        attempt_id = ""
        started = utc_now()
        start_monotonic = time.monotonic()
        try:
            conversation_id = self.client.create_conversation(title)
            # Command ids are scoped to the conversation so a fill re-run of
            # the same case gets a brand-new attempt instead of replaying the
            # original failed turn through the gateway idempotency layer.
            command_id = derive_command_id(run_id, case.case_id, conversation_id=conversation_id)
            applied_scope = self.client.set_scope(conversation_id, scope_doc_ids)
            if len(applied_scope) != len(scope_doc_ids):
                raise GatewayClientError(
                    "scope_mismatch",
                    "Gateway scope did not include the full corpus.",
                )
            turn_id, attempt_id, _submitted_scope = self.client.submit_turn(
                conversation_id,
                case.question_zh,
                command_id,
            )
            payload = self.client.poll_terminal(
                turn_id,
                timeout_seconds=self.case_timeout_seconds,
                command_id=command_id,
            )
            record = extract_turn_record(payload)
            status = str(payload.get("status", ""))
            if status == "completed":
                record.pop("attempt_id", None)
                return self._build_completed(
                    case,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    attempt_id=attempt_id,
                    started=started,
                    start_monotonic=start_monotonic,
                    **record,
                )
            return self._build_failure(
                case,
                conversation_id=conversation_id,
                turn_id=turn_id,
                attempt_id=attempt_id,
                started=started,
                start_monotonic=start_monotonic,
                record=record,
                status=status,
            )
        except GatewayClientError as exc:
            finished = utc_now()
            return CollectedCase(
                case_id=case.case_id,
                question_zh=case.question_zh,
                conversation_id=conversation_id,
                turn_id=turn_id,
                attempt_id=attempt_id,
                gateway_status="error",
                started_at=started,
                finished_at=finished,
                elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
                failure=FailureEnvelope(
                    code=exc.code,
                    retryable=exc.code in {"turn_timeout", "gateway_unavailable"},
                    public_message=str(exc)[:500],
                ),
                record_status="agent_failure",
                error_code=exc.code,
                error_message=str(exc)[:1000],
            )
        except Exception as exc:  # defensive: never silently lose a case
            finished = utc_now()
            return CollectedCase(
                case_id=case.case_id,
                question_zh=case.question_zh,
                conversation_id=conversation_id,
                turn_id=turn_id,
                attempt_id=attempt_id,
                gateway_status="error",
                started_at=started,
                finished_at=finished,
                elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
                record_status="collection_error",
                error_code="collection_error",
                error_message=f"{type(exc).__name__}: {exc}"[:1000],
            )

    def _build_completed(
        self,
        case: CaseInput,
        *,
        conversation_id: str,
        turn_id: str,
        attempt_id: str,
        started: str,
        start_monotonic: float,
        assistant_content: str,
        citations,
        answer_blocks,
        failure,
        **_: Any,
    ) -> CollectedCase:
        finished = utc_now()
        if self.agent_db_path is not None and attempt_id:
            projector = CheckpointProjector(self.agent_db_path)
            try:
                projection = projector.project(
                    attempt_id,
                    expected_turn_id=turn_id,
                    expected_conversation_id=conversation_id,
                )
            except Exception as exc:
                projection = {
                    "retrieved_contexts": [],
                    "retrieved_context_ids": [],
                    "retrieved_audit": [],
                    "checkpoint_digest": "",
                    "checkpoint_revision_fingerprint": "",
                }
                projection_error = f"{type(exc).__name__}: {exc}"[:500]
            else:
                projection_error = None
            finally:
                projector.close()
            if projection_error is not None:
                return CollectedCase(
                    case_id=case.case_id,
                    question_zh=case.question_zh,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    attempt_id=attempt_id,
                    gateway_status="completed",
                    outcome="answered",
                    assistant_content=assistant_content,
                    citations=citations,
                    answer_blocks=answer_blocks,
                    started_at=started,
                    finished_at=finished,
                    elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
                    record_status="evidence_unavailable",
                    error_code="checkpoint_projection_failed",
                    error_message=projection_error,
                )
            return CollectedCase(
                case_id=case.case_id,
                question_zh=case.question_zh,
                conversation_id=conversation_id,
                turn_id=turn_id,
                attempt_id=attempt_id,
                gateway_status="completed",
                outcome="answered",
                assistant_content=assistant_content,
                citations=citations,
                answer_blocks=answer_blocks,
                started_at=started,
                finished_at=finished,
                elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
                record_status="completed",
                checkpoint_digest=projection["checkpoint_digest"],
                checkpoint_revision_fingerprint=projection["checkpoint_revision_fingerprint"],
                retrieved_contexts=projection["retrieved_contexts"],
                retrieved_context_ids=projection["retrieved_context_ids"],
                retrieved_audit=projection["retrieved_audit"],
            )
        return CollectedCase(
            case_id=case.case_id,
            question_zh=case.question_zh,
            conversation_id=conversation_id,
            turn_id=turn_id,
            attempt_id=attempt_id,
            gateway_status="completed",
            outcome="answered",
            assistant_content=assistant_content,
            citations=citations,
            answer_blocks=answer_blocks,
            started_at=started,
            finished_at=finished,
            elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
            record_status="completed",
        )

    def _build_failure(
        self,
        case: CaseInput,
        *,
        conversation_id: str,
        turn_id: str,
        attempt_id: str,
        started: str,
        start_monotonic: float,
        record: dict[str, Any],
        status: str,
    ) -> CollectedCase:
        finished = utc_now()
        return CollectedCase(
            case_id=case.case_id,
            question_zh=case.question_zh,
            conversation_id=conversation_id,
            turn_id=turn_id,
            attempt_id=attempt_id,
            gateway_status=status,
            outcome=record.get("outcome"),
            research_status=record.get("research_status"),
            assistant_content=record.get("assistant_content", ""),
            citations=record.get("citations", []),
            answer_blocks=record.get("answer_blocks", []),
            started_at=started,
            finished_at=finished,
            elapsed_seconds=max(0.0, time.monotonic() - start_monotonic),
            failure=record.get("failure"),
            record_status="agent_failure",
            error_code=f"gateway_{status}",
            error_message="Research turn reached a non-completed terminal state.",
        )


def collect_run(
    cases: Sequence[CaseInput],
    *,
    run_id: str,
    run_dir: str | Path,
    scope_doc_ids: Sequence[str],
    client: GatewayClient,
    agent_db_path: str | Path | None = None,
    case_timeout_seconds: float = 600,
    poll_interval_seconds: float = 2.0,
) -> tuple[list[CollectedCase], dict[str, int]]:
    """Collect all cases serially, appending to ``cases.jsonl`` with fill.

    Already-``completed`` cases are skipped; every other case (never run,
    agent failure, collection error, evidence unavailable) is re-collected and
    appended.  Re-running the same run id therefore fills the gaps left by an
    interrupted or partially failed run without re-running successful answers.
    """
    run_dir = Path(run_dir)
    cases_path = run_dir / "cases.jsonl"
    collector = Collector(
        client,
        agent_db_path=agent_db_path,
        case_timeout_seconds=case_timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )
    existing = _existing_completed_cases(cases_path)
    results: list[CollectedCase] = []
    try:
        for case in cases:
            prior = existing.get(case.case_id)
            if prior is not None:
                results.append(prior)
                continue
            record = collector.collect_case(
                case,
                run_id=run_id,
                scope_doc_ids=scope_doc_ids,
            )
            _append_case(cases_path, record)
            results.append(record)
    finally:
        client.close()
    counts: dict[str, int] = {}
    for record in results:
        counts[record.record_status] = counts.get(record.record_status, 0) + 1
    return results, counts


__all__ = ["Collector", "collect_run", "derive_command_id", "utc_now"]

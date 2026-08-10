"""Contract tests for Gateway collection: body, scope, new conversation, polling."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from evaluation.collector import Collector, collect_run
from evaluation.dataset import CaseInput, CollectedCase
from evaluation.gateway_client import GatewayClient, GatewayClientError, derive_command_id
from conftest import CapturedGateway

SCOPE = ["doc_1", "doc_2", "doc_3"]


def _case(case_id: str = "Q0001") -> CaseInput:
    return CaseInput(case_id=case_id, question_zh="DeepWalk 为什么能学习节点表示？")


def _command_ids_for(gateway: CapturedGateway, run_id: str, case_id: str) -> list[str]:
    """Command ids for one case (per-collection unique via conversation)."""
    prefix = f"eval-{run_id}-{case_id}-"
    return [command_id for command_id in gateway.command_ids if command_id.startswith(prefix)]


def test_collect_case_body_and_scope(captured_gateway: CapturedGateway) -> None:
    collector = Collector(captured_gateway, case_timeout_seconds=30)
    record = collector.collect_case(_case(), run_id="run-1", scope_doc_ids=SCOPE)
    assert record.record_status == "completed"
    assert captured_gateway.conversation_count == 1
    assert captured_gateway.scope_requests == [SCOPE]
    # The captured POST body only carries question + commandId.
    for method, path, body in captured_gateway.requests:
        if path.endswith("/turns"):
            assert set(body) == {"question", "commandId"}
            assert body["question"] == "DeepWalk 为什么能学习节点表示？"
    assert captured_gateway.command_ids[0] == derive_command_id(
        "run-1", "Q0001", captured_gateway.last_conversation_id
    )


def test_submit_turn_accepts_response_without_scope_doc_ids() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "conversationId": "conv_1",
                "turnId": "turn_1",
                "attemptId": "attempt_turn_1_001",
                "status": "running",
                "data": {
                    "turnId": "turn_1",
                    "attemptId": "attempt_turn_1_001",
                    "attemptNumber": 1,
                    "status": "running",
                },
            },
        )
    )
    client = GatewayClient(
        "http://127.0.0.1:1",
        client=httpx.Client(transport=transport, base_url="http://eval.test"),
    )
    turn_id, attempt_id, scope = client.submit_turn("conv_1", "question", "cmd-1")
    assert turn_id == "turn_1"
    assert attempt_id == "attempt_turn_1_001"
    assert scope == []


def test_submit_turn_rejects_response_missing_turn_ids() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"data": {"attemptId": "attempt_turn_1_001", "status": "running"}},
        )
    )
    client = GatewayClient(
        "http://127.0.0.1:1",
        client=httpx.Client(transport=transport, base_url="http://eval.test"),
    )
    with pytest.raises(GatewayClientError, match="missing turn/attempt ids"):
        client.submit_turn("conv_1", "question", "cmd-1")


def test_each_case_gets_new_conversation(captured_gateway: CapturedGateway) -> None:
    collector = Collector(captured_gateway, case_timeout_seconds=30)
    first = collector.collect_case(_case("Q0001"), run_id="run-1", scope_doc_ids=SCOPE)
    second = collector.collect_case(_case("Q0085"), run_id="run-1", scope_doc_ids=SCOPE)
    assert first.conversation_id != second.conversation_id
    assert captured_gateway.conversation_count == 2


def test_scope_mismatch_marks_agent_failure() -> None:
    gateway = CapturedGateway()
    original = gateway.set_scope

    def bad_scope(conversation_id, doc_ids):
        original(conversation_id, doc_ids)
        return ["only_one"]

    gateway.set_scope = bad_scope
    collector = Collector(gateway, case_timeout_seconds=30)
    record = collector.collect_case(_case(), run_id="run-1", scope_doc_ids=SCOPE)
    assert record.record_status == "agent_failure"
    assert record.error_code == "scope_mismatch"


def test_timeout_forms_agent_failure_not_success() -> None:
    class TimeoutGateway(CapturedGateway):
        def poll_terminal(self, turn_id, *, timeout_seconds, command_id):
            raise GatewayClientError("turn_timeout", "timed out")

    gateway = TimeoutGateway()
    collector = Collector(gateway, case_timeout_seconds=5)
    record = collector.collect_case(_case(), run_id="run-1", scope_doc_ids=SCOPE)
    assert record.record_status == "agent_failure"
    assert record.error_code == "turn_timeout"
    assert record.assistant_content == ""


def test_collect_run_serial_and_append(tmp_path: Path) -> None:
    gateway = CapturedGateway()
    cases = [_case("Q0001"), _case("Q0085"), _case("Q0103")]
    run_dir = tmp_path / "run"
    results, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    assert len(results) == 3
    assert counts["completed"] == 3
    lines = (run_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    assert len([line for line in lines if line.strip()]) == 3
    assert all(
        isinstance(CollectedCase.model_validate(__import__("json").loads(line)), CollectedCase)
        for line in lines
        if line.strip()
    )


def test_collect_run_resume_skips_completed(tmp_path: Path) -> None:
    gateway = CapturedGateway()
    cases = [_case("Q0001"), _case("Q0085")]
    run_dir = tmp_path / "run"
    collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    first_command_ids = set(gateway.command_ids)
    # Truncate the JSONL so only one case is terminal, then re-run.
    lines = (run_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    (run_dir / "cases.jsonl").write_text("\n".join(lines[:1]) + "\n", encoding="utf-8")
    results, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    # The already-terminal Q0001 must NOT be resubmitted; Q0085 is recollected.
    assert len(_command_ids_for(gateway, "run-1", "Q0001")) == 1
    assert len(results) == 2
    assert set(gateway.command_ids) >= first_command_ids


def test_collect_run_resume_recollects_failed_and_evidence_unavailable(
    tmp_path: Path,
) -> None:
    gateway = CapturedGateway()
    cases = [_case("Q0001"), _case("Q0085"), _case("Q0103")]
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    # Q0001 previously failed collection, Q0085 completed, Q0103 had no
    # usable evidence projection.  Only Q0085 may be skipped on resume.
    (run_dir / "cases.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "case_id": "Q0001",
                        "question_zh": cases[0].question_zh,
                        "gateway_status": "error",
                        "record_status": "agent_failure",
                        "error_code": "turn_timeout",
                        "error_message": "timed out",
                    }
                ),
                json.dumps(
                    {
                        "case_id": "Q0085",
                        "question_zh": cases[1].question_zh,
                        "conversation_id": "conversation_old",
                        "turn_id": "turn_old",
                        "attempt_id": "attempt_old",
                        "gateway_status": "completed",
                        "outcome": "answered",
                        "assistant_content": "answer",
                        "record_status": "completed",
                        "elapsed_seconds": 10.0,
                    }
                ),
                json.dumps(
                    {
                        "case_id": "Q0103",
                        "question_zh": cases[2].question_zh,
                        "gateway_status": "completed",
                        "outcome": "answered",
                        "assistant_content": "answer",
                        "record_status": "evidence_unavailable",
                        "error_code": "checkpoint_projection_failed",
                        "error_message": "projection failed",
                        "elapsed_seconds": 10.0,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    results, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    # Failed and evidence-unavailable cases are re-collected; completed is not.
    assert len(_command_ids_for(gateway, "run-1", "Q0001")) == 1
    assert len(_command_ids_for(gateway, "run-1", "Q0085")) == 0
    assert len(_command_ids_for(gateway, "run-1", "Q0103")) == 1
    assert len(results) == 3
    assert all(record.record_status == "completed" for record in results)
    assert counts["completed"] == 3


def test_resume_recollects_failed_case_with_unique_command_id(tmp_path: Path) -> None:
    gateway = CapturedGateway(terminal_status="error")
    cases = [_case("Q0001")]
    run_dir = tmp_path / "run"
    _, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    assert counts["agent_failure"] == 1
    first_command_id = gateway.command_ids[0]
    _, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    assert counts["agent_failure"] == 1
    # A fill re-collection must start a brand-new attempt: the command id is
    # scoped to the fresh conversation, so the gateway idempotency layer
    # cannot replay the original failed turn.
    assert len(gateway.command_ids) == 2
    assert gateway.command_ids[1] != first_command_id
    assert len(set(gateway.command_ids)) == 2
    assert _command_ids_for(gateway, "run-1", "Q0001") == gateway.command_ids


def test_incomplete_tail_record_is_ignored_on_resume(tmp_path: Path) -> None:
    gateway = CapturedGateway()
    cases = [_case("Q0001")]
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "cases.jsonl").write_text('{"case_id": "Q0001", "record_status": "running"}\n', encoding="utf-8")
    results, counts = collect_run(
        cases,
        run_id="run-1",
        run_dir=run_dir,
        scope_doc_ids=SCOPE,
        client=gateway,
        case_timeout_seconds=30,
    )
    assert len(results) == 1
    assert results[0].record_status == "completed"

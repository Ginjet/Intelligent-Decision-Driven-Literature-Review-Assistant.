import json
from pathlib import Path

from examples.react_agent.trace import TraceRecorder


def test_trace_prints_tool_lifecycle_and_writes_redacted_json(
    tmp_path: Path, capsys
) -> None:
    trace = TraceRecorder(output_dir=tmp_path, console_detail="summary")
    trace.start_run("run_001")
    trace.tool_started(
        1,
        "search_documents",
        {"query": "rollback", "api_key": "secret"},
        "need candidates",
    )
    trace.http_completed(1, "POST", "/agent/search", 200, 18.5)
    trace.tool_completed(
        1, "search_documents", 21.0, {"candidate_count": 40}
    )
    path = trace.finish({"status": "answered"})

    output = capsys.readouterr().out
    assert "[01] CALL search_documents" in output
    assert "POST /agent/search" in output
    assert "21.0" in output
    assert "secret" not in output
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "secret" not in json.dumps(payload)
    assert payload["events"][-1]["event"] == "tool_completed"


def test_trace_never_serializes_image_base64(tmp_path: Path) -> None:
    trace = TraceRecorder(output_dir=tmp_path, console_detail="full")
    trace.start_run("run_002")
    trace.tool_completed(
        1,
        "view_pages",
        10.0,
        {"data_base64": "aGVsbG8=", "images": 1},
    )
    path = trace.finish({"status": "answered"})
    assert "aGVsbG8=" not in path.read_text(encoding="utf-8")


def test_trace_does_not_create_output_when_json_saving_is_disabled(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "disabled-traces"
    trace = TraceRecorder(
        output_dir=output_dir,
        console_detail="summary",
        save_json=False,
    )
    trace.start_run("run_disabled")
    trace.model_completed("decision", 5.0)

    path = trace.finish({"status": "answered"})

    assert path is None
    assert trace.last_path is None
    assert output_dir.exists() is False
    assert trace.events[0]["event"] == "model_completed"


def test_trace_records_native_model_error_and_repair_error(tmp_path: Path) -> None:
    trace = TraceRecorder(output_dir=tmp_path, console_detail="summary")
    trace.start_run("run_003")
    trace.model_error(
        "final_answer",
        {"type": "ValueError", "message": "Unknown observation_id: obs_999"},
        retrying=True,
        repair_error={
            "type": "ModelSchemaError",
            "message": "FinalAnswer violates its JSON schema",
        },
    )
    path = trace.finish(
        {
            "status": "failed",
            "error": {
                "code": "citation_validation_error",
                "details": {
                    "original_error": {
                        "type": "ValueError",
                        "message": "Unknown observation_id: obs_999",
                    },
                    "repair_error": {
                        "type": "ModelSchemaError",
                        "message": "FinalAnswer violates its JSON schema",
                    },
                },
            },
        }
    )

    payload = json.loads(path.read_text(encoding="utf-8"))
    event = payload["events"][0]
    assert event["event"] == "model_error"
    assert event["error"]["type"] == "ValueError"
    assert event["repair_error"]["type"] == "ModelSchemaError"

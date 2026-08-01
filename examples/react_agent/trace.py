"""Real-time, redacted trace recording for one Agent run."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path


SENSITIVE_KEYS = {
    "api_key",
    "authorization",
    "data_base64",
    "reasoning_encrypted_content",
}


def redact(value: object) -> object:
    """Return a recursively redacted JSON-compatible value."""

    if isinstance(value, Mapping):
        return {
            str(key): (
                "<redacted>"
                if str(key).lower() in SENSITIVE_KEYS
                else redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return [redact(item) for item in value]
    return value


def _display(value: object) -> str:
    return json.dumps(redact(value), ensure_ascii=False, sort_keys=True)


class TraceRecorder:
    def __init__(
        self,
        *,
        output_dir: Path,
        console_detail: str,
        save_json: bool = True,
        writer: Callable[[str], None] = print,
    ) -> None:
        if console_detail not in {"summary", "full"}:
            raise ValueError("console_detail must be 'summary' or 'full'")
        if not isinstance(save_json, bool):
            raise TypeError("save_json must be a boolean")
        self.run_id: str | None = None
        self.output_dir = Path(output_dir)
        self.console_detail = console_detail
        self.save_json = save_json
        self.writer = writer
        self.events: list[dict[str, object]] = []
        self.last_path: Path | None = None

    def start_run(self, run_id: str) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be non-empty")
        self.run_id = run_id.strip()
        self.events = []
        self.last_path = None

    def _require_run(self) -> None:
        if self.run_id is None:
            raise RuntimeError("Trace run has not started")

    def _write(self, line: str) -> None:
        self.writer(str(redact(line)))

    def _append(self, event: dict[str, object]) -> None:
        self._require_run()
        safe_event = redact(event)
        if not isinstance(safe_event, dict):  # pragma: no cover - fixed above
            raise TypeError("trace event must be an object")
        self.events.append(safe_event)

    def query_plan_completed(
        self,
        plan: dict[str, object],
        elapsed_ms: float | None = None,
    ) -> None:
        event: dict[str, object] = {"event": "query_plan_completed", "plan": plan}
        suffix = ""
        if elapsed_ms is not None:
            event["elapsed_ms"] = elapsed_ms
            suffix = f", {elapsed_ms:.1f} ms"
        self._write(f"[PLAN] query plan ready{suffix}")
        if self.console_detail == "full":
            self._write(f"       {_display(plan)}")
        self._append(event)

    def model_completed(
        self,
        phase: str,
        elapsed_ms: float,
        summary: dict[str, object] | None = None,
    ) -> None:
        safe_summary = {} if summary is None else summary
        self._write(f"[MODEL] {phase}, {elapsed_ms:.1f} ms")
        if self.console_detail == "full" and safe_summary:
            self._write(f"        {_display(safe_summary)}")
        self._append(
            {
                "event": "model_completed",
                "phase": phase,
                "elapsed_ms": elapsed_ms,
                "summary": safe_summary,
            }
        )

    def model_error(
        self,
        phase: str,
        error: Mapping[str, object],
        *,
        elapsed_ms: float | None = None,
        retrying: bool = False,
        repair_error: Mapping[str, object] | None = None,
    ) -> None:
        """Record model validation failures without hiding the native cause."""

        suffix = ""
        if elapsed_ms is not None:
            suffix = f", {elapsed_ms:.1f} ms"
        self._write(f"[MODEL] {phase} error{suffix}")
        self._write(f"       error: {_display(error)}")
        if repair_error is not None:
            self._write(f"       repair_error: {_display(repair_error)}")
        event: dict[str, object] = {
            "event": "model_error",
            "phase": phase,
            "error": dict(error),
            "retrying": retrying,
        }
        if elapsed_ms is not None:
            event["elapsed_ms"] = elapsed_ms
        if repair_error is not None:
            event["repair_error"] = dict(repair_error)
        self._append(event)

    def tool_started(
        self,
        step: int,
        tool: str,
        arguments: dict[str, object],
        reason: str,
    ) -> None:
        self._write(f"[{step:02d}] CALL {tool}")
        self._write(f"     reason: {reason}")
        if self.console_detail == "full":
            self._write(f"     args: {_display(arguments)}")
        self._append(
            {
                "event": "tool_started",
                "step": step,
                "tool": tool,
                "arguments": arguments,
                "reason": reason,
            }
        )

    def http_completed(
        self,
        step: int,
        method: str,
        path: str,
        status: int,
        elapsed_ms: float,
    ) -> None:
        self._write(
            f"     HTTP {method} {path} -> {status}, {elapsed_ms:.1f} ms"
        )
        self._append(
            {
                "event": "http_completed",
                "step": step,
                "method": method,
                "path": path,
                "status": status,
                "elapsed_ms": elapsed_ms,
            }
        )

    def tool_completed(
        self,
        step: int,
        tool: str,
        elapsed_ms: float,
        summary: dict[str, object],
        result: dict[str, object] | None = None,
    ) -> None:
        self._write(f"[{step:02d}] OK {tool}, {elapsed_ms:.1f} ms")
        if summary:
            self._write(f"     result: {_display(summary)}")
        event: dict[str, object] = {
            "event": "tool_completed",
            "step": step,
            "tool": tool,
            "elapsed_ms": elapsed_ms,
            "result_summary": summary,
        }
        if result is not None:
            event["result"] = result
        self._append(event)

    def tool_failed(
        self,
        step: int,
        tool: str,
        elapsed_ms: float,
        error: dict[str, object],
    ) -> None:
        self._write(f"[{step:02d}] ERROR {tool}, {elapsed_ms:.1f} ms")
        self._write(f"     error: {_display(error)}")
        self._append(
            {
                "event": "tool_failed",
                "step": step,
                "tool": tool,
                "elapsed_ms": elapsed_ms,
                "error": error,
            }
        )

    def finish(self, result: dict[str, object]) -> Path | None:
        self._require_run()
        if not self.save_json:
            self.last_path = None
            return None
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / f"{self.run_id}.json"
        payload = redact(
            {"run_id": self.run_id, "events": self.events, "result": result}
        )
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.last_path = target
        return target


__all__ = ["SENSITIVE_KEYS", "TraceRecorder", "redact"]

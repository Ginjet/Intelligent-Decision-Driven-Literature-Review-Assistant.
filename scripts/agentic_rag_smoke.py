"""Run one controlled Agentic RAG turn and write a minimal live-smoke record."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from threading import Event, Thread
import time

from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import load_agent_config
from pageindex_agent.domain import PublicFailure, TurnResult
from pageindex_agent.ports import ProgressEvent


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document", type=Path, help="Local PDF or Markdown document to upload")
    parser.add_argument("question", help="One document question")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--profile", default="text", choices=("text", "vision"), help="Capability fallback when --profile-id is omitted")
    parser.add_argument("--profile-id", default=None, help="Configured profile ID to use for the live smoke")
    parser.add_argument("--recovery", action="store_true", help="Pause after the first evidence event and continue from a new Attempt")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Smoke record path; defaults to .local/agent-runs/agentic-rag-<timestamp>.json",
    )
    return parser


def _safe_result(value: TurnResult | PublicFailure) -> dict[str, object]:
    if isinstance(value, TurnResult):
        return {
            "outcome": value.outcome,
            "stop_reason": value.stop_reason,
            "citations": [
                {
                    "citation_id": item.citation_id,
                    "doc_id": item.doc_id,
                    "document_revision": item.document_revision,
                    "source_kind": item.source_kind,
                    "physical_page": item.physical_page,
                    "start_line": item.start_line,
                    "end_line": item.end_line,
                    "asset_id": item.asset_id,
                }
                for item in value.citations
            ],
        }
    return {
        "failure_code": value.failure_code,
        "retryable": value.retryable,
        "public_message": value.public_message,
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = args.output or Path(".local/agent-runs") / f"agentic-rag-{timestamp}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, object] = {
        "profile": args.profile,
        "document": args.document.name,
        "question": args.question,
        "status": "unknown",
    }
    application = None
    trace: list[dict[str, object]] = []
    try:
        config = load_agent_config(args.config)
        if args.profile_id:
            if args.profile_id not in config.profiles:
                raise RuntimeError(f"Configured profile {args.profile_id!r} is unavailable.")
            selected_name = args.profile_id
        else:
            matching_profiles = [
                name
                for name, profile in config.profiles.items()
                if profile.vision is (args.profile == "vision")
            ]
            if not matching_profiles:
                raise RuntimeError(f"No configured model profile matches --profile {args.profile}.")
            selected_name = config.active_profile if config.active_profile in matching_profiles else sorted(matching_profiles)[0]
        config = config.model_copy(update={"active_profile": selected_name})
        record["model_profile"] = selected_name
        record["vision_capability"] = config.profile(selected_name).vision
        record["pageindex_base_url"] = config.pageindex.base_url
        application = build_application(config)
        content = args.document.read_bytes()
        document = application.upload_document(args.document.name, content)
        conversation = application.create_conversation("Agentic RAG smoke")
        application.set_scope(conversation.conversation_id, [document.doc_id])
        evidence_seen = Event()
        pause_committed = Event()
        first_attempt_id: str | None = None

        def capture(event: ProgressEvent) -> None:
            if event.tool_name is None and event.kind not in {"complete", "error"}:
                return
            trace.append(
                {
                    "kind": event.kind,
                    "tool_name": event.tool_name,
                    "effect": dict(event.effect or {}),
                    "handle_kinds": list(event.handle_kinds),
                    "observation_count": event.observation_count,
                    "budget": dict(event.budget or {}),
                    "error_code": event.error_code,
                    "retryable": event.retryable,
                }
            )
            if args.recovery and event.observation_count > 0 and first_attempt_id and not pause_committed.is_set():
                application.repository.pause_attempt(first_attempt_id)
                pause_committed.set()
                evidence_seen.set()

        if not args.recovery:
            result = application.submit_turn(conversation.conversation_id, args.question, capture)
        else:
            first_result: dict[str, object] = {}

            def run_first_attempt() -> None:
                try:
                    first_result["value"] = application.submit_turn(conversation.conversation_id, args.question, capture)
                except Exception as exc:  # The paused owner is expected to lose write eligibility.
                    first_result["exception"] = type(exc).__name__

            worker = Thread(target=run_first_attempt, name="live-recovery-first", daemon=True)
            worker.start()
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline and first_attempt_id is None:
                turns = application.repository.list_turns(conversation.conversation_id)
                if turns:
                    attempt = application.repository.latest_attempt(turns[-1].turn_id)
                    first_attempt_id = attempt.attempt_id if attempt else None
                time.sleep(0.05)
            if first_attempt_id is None:
                raise RuntimeError("The live smoke did not create its first Attempt.")
            if not evidence_seen.wait(max(0.0, deadline - time.monotonic())):
                raise RuntimeError("The live smoke did not reach an evidence boundary before completion.")
            worker.join(timeout=30)
            record["first_attempt_completion"] = (
                "ownership_lost" if "exception" in first_result else "returned"
            )
            source = application.repository.get_attempt(first_attempt_id)
            if source is None or source.status != "paused":
                raise RuntimeError("The first live Attempt did not remain paused for recovery.")
            turn = application.repository.get_turn(source.turn_id)
            if turn is None:
                raise RuntimeError("The live smoke turn is unavailable after pause.")
            target_attempt_id = f"attempt_{turn.turn_id}_{source.attempt_number + 1:03d}"
            snapshot, restored = application.prepare_recovery(
                turn.turn_id,
                source.attempt_id,
                target_attempt_id,
                reason="manual_continue",
            )
            successor = application.repository.create_recovery_attempt(
                turn.turn_id,
                source.attempt_id,
                profile_snapshot=source.profile_snapshot,
                protocol_fingerprint=source.protocol_fingerprint,
                resume_reason="manual_continue",
                checkpoint=snapshot.model_dump(mode="json"),
            )
            result = application.execute_attempt(
                turn.turn_id,
                successor.attempt_id,
                capture,
                restored_context=restored,
                recovery_context={
                    "reason": "manual_continue",
                    "source_attempt_id": source.attempt_id,
                    "target_attempt_id": successor.attempt_id,
                },
            )
            record["attempt_chain"] = [
                {
                    "attempt_id": item.attempt_id,
                    "number": item.attempt_number,
                    "source_attempt_id": item.source_attempt_id,
                    "status": item.status,
                    "checkpoint_available": bool(application.repository.load_latest_checkpoint(item.attempt_id)),
                }
                for item in application.repository.list_attempts(turn.turn_id)
            ]
        record["result"] = _safe_result(result)
        record["trace"] = trace
        if isinstance(result, TurnResult):
            record["status"] = "passed" if args.recovery else "partial"
            record["status_note"] = "The live recovery completed with a new model session." if args.recovery else "The live turn completed; answer quality still requires human review against the source."
        else:
            record["status_note"] = "The live path returned a classified public failure."
    except Exception as exc:
        code = getattr(exc, "code", "unknown")
        record["error"] = {"code": str(code), "message": str(getattr(exc, "public_message", exc))[:500]}
        record["status_note"] = "External credentials or services prevented a live conclusion."
    finally:
        if application is not None:
            application.close()
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": record["status"], "output": str(output)}, ensure_ascii=False))
    return 0 if record["status"] in {"partial", "passed"} else 2


if __name__ == "__main__":
    sys.exit(main())

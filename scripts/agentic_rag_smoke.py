"""Run one controlled Agentic RAG turn and write a minimal live-smoke record."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import load_agent_config
from pageindex_agent.domain import PublicFailure, TurnResult
from pageindex_agent.ports import ProgressEvent


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document", type=Path, help="Local PDF or Markdown document to upload")
    parser.add_argument("question", help="One document question")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--profile", default="text", choices=("text", "vision"))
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

        result = application.submit_turn(conversation.conversation_id, args.question, capture)
        record["result"] = _safe_result(result)
        record["trace"] = trace
        if isinstance(result, TurnResult):
            record["status"] = "partial"
            record["status_note"] = "The live turn completed; answer quality still requires human review against the source."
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

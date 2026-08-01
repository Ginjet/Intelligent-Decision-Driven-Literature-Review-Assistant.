"""Interactive terminal entry point for the HTTP-only Agent."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO
from uuid import uuid4

from .citations import render_answer
from .config import AgentConfig, ConfigError, load_agent_config
from .contracts import DocumentRef
from .model_client import OpenAIChatModelClient
from .orchestrator import AgentOrchestrator, AgentRunError
from .pageindex_client import PageIndexClient, UrllibJsonTransport
from .tools import ToolExecutor
from .trace import TraceRecorder


def run_repl(
    orchestrator: AgentOrchestrator,
    *,
    input_stream: TextIO = sys.stdin,
    output_stream: TextIO = sys.stdout,
) -> None:
    """Read independent questions until ``/exit`` or end-of-file."""

    while True:
        output_stream.write("question> ")
        output_stream.flush()
        line = input_stream.readline()
        if line == "":
            return
        question = line.strip()
        if not question:
            continue
        if question == "/exit":
            return
        if question in {"/trace summary", "/trace full"}:
            orchestrator.trace.console_detail = question.rsplit(" ", 1)[1]
            continue
        if question == "/last":
            output_stream.write(orchestrator.last_run_summary() + "\n")
            continue

        try:
            result = orchestrator.run_question(question)
        except AgentRunError as exc:
            output_stream.write(f"\nRUN FAILED [{exc.code}] {exc}\n")
            if exc.trace_path is not None:
                output_stream.write(f"TRACE SAVED {exc.trace_path}\n\n")
            else:
                output_stream.write("TRACE NOT SAVED (disabled)\n\n")
            continue

        output_stream.write("\nANSWER\n")
        output_stream.write(render_answer(result.answer, result.state.citations) + "\n")
        if result.trace_path is not None:
            output_stream.write(f"\nTRACE SAVED {result.trace_path}\n\n")
        else:
            output_stream.write("\nTRACE NOT SAVED (disabled)\n\n")


def _startup_contract_check(
    client: PageIndexClient,
    trace: TraceRecorder,
) -> None:
    """Verify the public Agent document endpoint before any model request."""

    startup_id = f"startup_{uuid4().hex}"
    trace.start_run(startup_id)
    try:
        payload = client.list_documents(limit=1, step=0)
        documents = payload.get("documents")
        if not isinstance(documents, list):
            raise RuntimeError("/agent/documents returned an invalid documents list")
        for raw in documents:
            if not isinstance(raw, dict):
                raise RuntimeError("/agent/documents returned an invalid document ref")
            DocumentRef.model_validate(raw)
        trace.finish(
            {
                "status": "startup_contract_ok",
                "document_count": len(documents),
            }
        )
    except Exception as exc:
        try:
            trace.finish(
                {
                    "status": "startup_contract_failed",
                    "error": {"code": "startup_contract_error", "message": str(exc)},
                }
            )
        finally:
            raise


def _build_orchestrator(config: AgentConfig) -> tuple[AgentOrchestrator, TraceRecorder]:
    trace = TraceRecorder(
        output_dir=config.trace.output_dir,
        console_detail=config.trace.console_detail,
        save_json=config.trace.save_json,
    )
    pageindex = PageIndexClient(
        config.pageindex.base_url,
        config.pageindex.timeout_seconds,
        UrllibJsonTransport(),
        trace,
    )
    tools = ToolExecutor(
        pageindex,
        trace,
        candidate_batch_size=config.runtime.candidate_batch_size,
        vision_enabled=config.model.vision,
    )
    model = OpenAIChatModelClient(config.model)
    orchestrator = AgentOrchestrator(model, tools, trace, config.runtime)
    return orchestrator, trace


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PageIndex HTTP ReAct Agent")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to the shared PageIndex TOML configuration",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        config = load_agent_config(args.config)
        orchestrator, trace = _build_orchestrator(config)
        _startup_contract_check(
            orchestrator.tools.client,
            trace,
        )
    except (ConfigError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"Agent startup failed: {exc}") from exc

    print(
        "PageIndex Agent ready "
        f"(model={config.model.model}, wire_api={config.model.wire_api}, "
        f"vision={config.model.vision}, pageindex={config.pageindex.base_url}, "
        f"max_actions={config.runtime.max_agent_actions}, "
        f"trace={config.trace.console_detail})"
    )
    run_repl(orchestrator)


__all__ = ["main", "run_repl"]

"""Real-model multi-document scope smoke for the Agent search contract."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Mapping

from pageindex_agent.bootstrap import build_application
from pageindex_agent.config import load_agent_config
from pageindex_agent.domain import ResearchLimits, TurnRequest
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class CountingResearchView:
    def __init__(self, inner: Any):
        self.inner = inner
        self.search_calls: list[dict[str, Any]] = []
        self.parsed_page_calls: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def search(
        self,
        bm25_query: str,
        semantic_query: str,
        doc_ids: Any,
        **kwargs: Any,
    ) -> Mapping[str, Any]:
        self.search_calls.append(
            {
                "bm25_query": bm25_query,
                "semantic_query": semantic_query,
                "doc_ids": list(doc_ids),
            }
        )
        return self.inner.search(bm25_query, semantic_query, doc_ids, **kwargs)

    def parsed_pages(self, refs: Any, include: Any = ("text", "blocks", "assets")) -> Any:
        for ref in refs:
            if isinstance(ref, Mapping):
                self.parsed_page_calls.append(
                    {
                        "doc_id": ref.get("doc_id"),
                        "document_revision": ref.get("document_revision"),
                        "physical_page": ref.get("physical_page"),
                    }
                )
        return self.inner.parsed_pages(refs, include)


def _safe_tool_result(result: Mapping[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {
        "status": result.get("status"),
        "result_set_id": result.get("result_set_id"),
    }
    error = result.get("error")
    if isinstance(error, Mapping):
        safe["error"] = {
            "code": error.get("code"),
            "message": str(error.get("message", ""))[:300],
            "retryable": error.get("retryable"),
            "details": error.get("details"),
        }
    navigation = result.get("navigation")
    if isinstance(navigation, list):
        safe["document_match_count"] = sum(
            1 for item in navigation if isinstance(item, Mapping) and item.get("kind") == "document_match"
        )
        safe["node_candidate_handles"] = sum(
            1 for item in navigation if isinstance(item, Mapping) and item.get("kind") == "candidate"
        )
        summaries = [item for item in navigation if isinstance(item, Mapping) and item.get("kind") == "search_summary"]
        if summaries:
            safe["search_summary"] = summaries[-1]
    handles = result.get("handles")
    if isinstance(handles, list):
        safe["handle_kinds"] = [item.get("kind") for item in handles if isinstance(item, Mapping)]
    observations = result.get("observations")
    if isinstance(observations, list):
        safe["observation_count"] = len(observations)
        safe["observation_refs"] = [
            {key: item.get(key) for key in ("doc_id", "physical_page", "start_line", "end_line", "node_id")}
            for item in observations[:3]
            if isinstance(item, Mapping) and isinstance(item.get("source_ref"), Mapping)
        ]
    warnings = result.get("warnings")
    if isinstance(warnings, list):
        safe["warnings"] = [
            {"code": item.get("code"), "message": str(item.get("message", ""))[:200]}
            for item in warnings
            if isinstance(item, Mapping)
        ]
    return safe


class RecordingSession:
    def __init__(self, inner: Any):
        self.inner = inner
        self.tool_calls: list[dict[str, Any]] = []
        self.tool_results: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def next_step(self, step_input: Any) -> Any:
        for output in step_input.tool_outputs:
            self.tool_results.append(
                {
                    "call_id": output.call_id,
                    "name": output.name,
                    "result": _safe_tool_result(output.result),
                }
            )
        step = self.inner.next_step(step_input)
        for call in step.function_calls:
            self.tool_calls.append({"call_id": call.call_id, "name": call.name, "arguments": dict(call.arguments)})
        return step


def _build_request(application: Any, scope_ids: list[str], question: str) -> TurnRequest:
    documents = application._scope_documents(scope_ids)
    runtime = application.runtime
    return TurnRequest(
        turn_id=f"smoke_{_now()}",
        conversation_id="smoke",
        user_message_id="smoke_user",
        question=question,
        scope_doc_ids=list(scope_ids),
        documents=documents,
        resolved_context=None,
        limits=ResearchLimits(
            max_actions=int(getattr(runtime, "max_actions", 12)),
            max_no_progress_actions=int(getattr(runtime, "max_no_progress_actions", 3)),
            max_visual_actions=int(getattr(runtime, "max_visual_actions", 3)),
            max_batch_items=int(getattr(runtime, "max_batch_items", 3)),
            max_description_chars=int(getattr(runtime, "max_description_chars", 4000)),
            max_attachment_bytes=int(getattr(runtime, "max_attachment_bytes", 8_000_000)),
            max_attachments=int(getattr(runtime, "max_attachments", 4)),
            max_observation_chars=int(getattr(runtime, "max_observation_chars", 12000)),
            model_timeout_seconds=float(getattr(runtime, "model_timeout_seconds", 120)),
            context_window_tokens=int(getattr(runtime, "context_window_tokens", 1_000_000)),
            max_output_tokens=int(getattr(runtime, "max_output_tokens", 8_192)),
            turn_input_soft_limit=int(getattr(runtime, "turn_input_soft_limit", 900_000)),
            turn_input_hard_limit=int(getattr(runtime, "turn_input_hard_limit", 1_000_000)),
            protocol_margin_tokens=int(getattr(runtime, "protocol_margin_tokens", 8_192)),
            finalization_margin_tokens=int(getattr(runtime, "finalization_margin_tokens", 32_768)),
        ),
    )


def _run_scenario(application: Any, view: CountingResearchView, scope_ids: list[str], question: str) -> dict[str, Any]:
    original_session_factory = application.runner.session_factory
    original_view = application.runner.view
    sessions: list[RecordingSession] = []

    def make_recorder() -> RecordingSession:
        recorder = RecordingSession(original_session_factory())
        sessions.append(recorder)
        return recorder

    application.runner.session_factory = make_recorder
    application.runner.view = view
    request = _build_request(application, scope_ids, question)
    recorder = sessions[0] if sessions else RecordingSession(original_session_factory())
    try:
        result = application.runner.run(request, lambda _event: None)
        recorder = sessions[0] if sessions else recorder
    except Exception as exc:
        return {
            "status": "error",
            "error": {"type": type(exc).__name__, "message": str(getattr(exc, "public_message", exc))[:500]},
            "tool_calls": recorder.tool_calls,
            "tool_results": recorder.tool_results,
            "search_calls": list(view.search_calls),
        }
    finally:
        application.runner.session_factory = original_session_factory
        application.runner.view = original_view
    return {
        "status": getattr(result, "outcome", "unknown"),
        "stop_reason": getattr(result, "stop_reason", None),
        "tool_calls": recorder.tool_calls,
        "tool_results": recorder.tool_results,
        "search_calls": list(view.search_calls),
    }


def _controlled_out_of_scope(application: Any, view: CountingResearchView, scope_ids: list[str]) -> dict[str, Any]:
    before = len(view.search_calls)
    request = _build_request(application, scope_ids, "scope probe")
    context = ResearchContext.create(request)
    tools = ResearchTools(view, context, formal=True)
    tools.execute(
        "manage_research_ledger",
        {
            "objective": "scope probe",
            "action": "create",
            "new_items": [{"kind": "evidence_task", "text": "probe"}],
            "updates": [],
        },
    )
    result = tools.execute(
        "search",
        {
            "objective": "scope probe",
            "bm25_query": "probe",
            "semantic_query": "probe",
            "doc_ids": ["doc_outside_workspace"],
            "evidence_task_ids": ["et_001"],
        },
    )
    after = len(view.search_calls)
    return {
        "backend_search_calls": after - before,
        "error": result.get("error"),
        "allowed_doc_ids": (
            result.get("error", {}).get("details", {}).get("allowed_values", {}).get("doc_ids")
            if isinstance(result.get("error"), dict)
            else None
        ),
    }


def _select_scope(application: Any, args: argparse.Namespace) -> list[str]:
    documents = application.list_documents()
    if args.scope_doc_ids:
        by_id = {item.doc_id: item for item in documents}
        missing = [item for item in args.scope_doc_ids if item not in by_id]
        if missing:
            raise RuntimeError(f"scope documents unavailable: {missing}")
        return list(args.scope_doc_ids)
    names = {item.doc_id: item.doc_name for item in documents}
    preferred = ["P06", "P07", "ASIL"]
    selected: list[str] = []
    for needle in preferred:
        matches = [doc_id for doc_id, name in names.items() if needle.lower() in name.lower()]
        if matches:
            selected.append(matches[0])
    if len(selected) < 3:
        raise RuntimeError("backend must expose at least three documents; upload P06/P07/ASIL or pass --scope-doc-ids")
    return selected[:3]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--scope-doc-ids", default="")
    parser.add_argument("--output-root", type=Path, default=Path(".local/agent-runs/agent-search-scope-smoke"))
    args = parser.parse_args(argv)
    run_id = f"scope-smoke-{_now()}"
    output = Path(args.output_root) / run_id / "smoke-record.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "run_id": run_id,
        "status": "unknown",
        "scope_ids": [],
        "scenarios": {},
        "evidence_reads": [],
    }
    application = None
    try:
        config = load_agent_config(args.config)
        profile = config.profile()
        record["profile_name"] = config.active_profile
        record["model"] = profile.model
        record["base_url"] = profile.base_url
        application = build_application(config)
        scope_ids = _select_scope(application, args)
        record["scope_ids"] = scope_ids
        view = CountingResearchView(application.research_view)

        full_question = (
            "请建立证据任务，并且只调用一次 search：doc_ids 必须为 null 或包含全部三篇文档 ID，"
            "不要拆成单篇搜索。查询覆盖 SDCN、DEC 与 ASIL 在深度聚类中的核心区别。"
        )
        subset_question = (
            "请建立证据任务，并且只搜索 SDCN（P06 Structural Deep Clustering Network）这一篇论文，总结其主要创新。"
        )
        record["scenarios"]["full_scope"] = _run_scenario(application, view, scope_ids, full_question)
        record["scenarios"]["subset"] = _run_scenario(application, view, scope_ids, subset_question)
        record["scenarios"]["out_of_scope_controlled"] = _controlled_out_of_scope(application, view, scope_ids)
        record["evidence_reads"] = list(view.parsed_page_calls)

        full_search = record["scenarios"]["full_scope"].get("search_calls", [])
        subset_search = record["scenarios"]["subset"].get("search_calls", [])
        full_ok = any(set(item.get("doc_ids", [])) == set(scope_ids) for item in full_search)
        subset_ok = any(
            bool(item.get("doc_ids"))
            and set(item.get("doc_ids", [])) != set(scope_ids)
            and set(item.get("doc_ids", [])) <= set(scope_ids)
            for item in subset_search
        )
        evidence_ok = bool(view.parsed_page_calls)
        scope_out_ok = record["scenarios"]["out_of_scope_controlled"].get("backend_search_calls") == 0
        subset_note = (
            "passed"
            if subset_ok
            else "unknown/not-triggered"
        )
        if full_ok and evidence_ok and scope_out_ok and subset_ok:
            record["status"] = "passed"
            record["status_note"] = "full-scope search, subset search, node->page evidence read, and scope-out blocking all confirmed."
        else:
            record["status"] = "partial"
            record["status_note"] = (
                f"full_ok={full_ok}, subset_ok={subset_ok}, evidence_ok={evidence_ok}, "
                f"scope_out_ok={scope_out_ok}; subset may be {subset_note}."
            )
    except Exception as exc:
        record["error"] = {
            "type": type(exc).__name__,
            "code": getattr(exc, "code", "unknown"),
            "message": str(getattr(exc, "public_message", exc))[:500],
        }
        record["status_note"] = "The smoke could not complete a real conclusion."
    finally:
        if application is not None:
            application.close()
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": record["status"], "output": str(output)}, ensure_ascii=False))
    return 0 if record["status"] == "passed" else 2 if record["status"] == "partial" else 3


if __name__ == "__main__":
    sys.exit(main())

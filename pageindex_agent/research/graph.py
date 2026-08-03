"""One synchronous LangGraph for a single evidence-bounded turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import re
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

from ..domain import CitationSnapshot, TurnRequest, TurnResult
from ..ports import ModelTurnSession, PageIndexResearchView
from .contracts import Clarification, Decision, FinalAnswer, QueryPlan
from .state import (
    CitationRegistry,
    ResearchContext,
    ResearchContractError,
    normalize_answer_evidence,
)
from .tools import ResearchTools


_EXPLICIT_PAGE_RE = re.compile(r"\b(?:physical\s+)?page\s+(\d+)\b", re.IGNORECASE)


def _explicit_page_id(context: ResearchContext) -> str | None:
    if len(context.request.scope_doc_ids) != 1:
        return None
    matches = _EXPLICIT_PAGE_RE.findall(context.request.question)
    if len(matches) != 1:
        return None
    page = int(matches[0])
    doc_id = context.request.scope_doc_ids[0]
    document = context.documents_by_id.get(doc_id)
    if document is None or document.page_count is None or not 1 <= page <= document.page_count:
        return None
    page_id = f"page_{len(context.page_refs) + 1:03d}"
    context.page_refs[page_id] = {
        "doc_id": doc_id,
        "document_revision": document.document_revision,
        "physical_page": page,
    }
    return page_id


class _GraphState(TypedDict):
    context: ResearchContext
    plan: NotRequired[QueryPlan | None]
    decision: NotRequired[Decision | None]
    clarification: NotRequired[Clarification | None]
    tool_results: NotRequired[list[dict[str, Any]]]
    must_finalize: NotRequired[bool]
    result: NotRequired[TurnResult]


class ResearchTurnRunner:
    def __init__(
        self,
        view: PageIndexResearchView,
        session_factory: Callable[[], ModelTurnSession],
        *,
        max_actions: int = 12,
        max_no_progress_actions: int = 3,
    ):
        self.view = view
        self.session_factory = session_factory
        self.max_actions = max_actions
        self.max_no_progress_actions = max_no_progress_actions

    def run(self, request: TurnRequest, progress: Callable[[str], None] | None = None) -> TurnResult:
        session = self.session_factory()
        context = ResearchContext.create(request)
        tools = ResearchTools(self.view, context, vision=bool(getattr(session, "vision", False)))
        context.vision_enabled = tools.vision
        progress = progress or (lambda _stage: None)

        def plan_node(state: _GraphState) -> dict[str, Any]:
            progress("planning")
            try:
                response = session.plan_or_clarify(request)
            except Exception as exc:
                if getattr(exc, "code", None) in {"provider_unavailable", "pageindex_unavailable", "stale_revision"}:
                    raise
                response = self._repair(session, "plan", exc)
            if isinstance(response, Clarification):
                return {"clarification": response}
            if not isinstance(response, QueryPlan):
                raise ResearchContractError("invalid_model_output", "The model returned an invalid research plan.")
            return {"plan": response}

        def bootstrap_node(state: _GraphState) -> dict[str, Any]:
            progress("searching")
            plan = state.get("plan")
            if plan is None:
                raise ResearchContractError("invalid_model_output", "A research plan is required.")
            context.action_count += 1
            result = self._execute_tool(tools, "search_documents", {"query": plan.standalone_query}, session, context=context)
            tool_results = [result]
            explicit_page_id = (
                _explicit_page_id(context)
                if getattr(plan, "visual_intent", False) and tools.vision
                else None
            )
            if explicit_page_id is not None and context.action_count < self.max_actions:
                context.action_count += 1
                tool_results.append(
                    self._execute_tool(
                        tools,
                        "view_pages",
                        {"page_ids": [explicit_page_id]},
                        session,
                        context=context,
                    )
                )
            elif (
                getattr(plan, "visual_intent", False)
                and tools.vision
                and result.get("candidate_ids")
                and context.action_count < self.max_actions
            ):
                context.action_count += 1
                window = self._execute_tool(
                    tools,
                    "explore_page_window",
                    {"candidate_ids": result["candidate_ids"][:1]},
                    session,
                    context=context,
                )
                tool_results.append(window)
                page_ids = window.get("page_ids")
                if isinstance(page_ids, list) and page_ids and context.action_count < self.max_actions:
                    context.action_count += 1
                    anchor_page = page_ids[len(page_ids) // 2]
                    tool_results.append(
                        self._execute_tool(
                            tools,
                            "view_pages",
                            {"page_ids": [anchor_page]},
                            session,
                            context=context,
                        )
                    )
            context.no_progress_count = 0 if result.get("candidate_ids") else 1
            must_finalize = (
                context.action_count >= self.max_actions
                or context.no_progress_count >= self.max_no_progress_actions
            )
            return {"tool_results": tool_results, "must_finalize": must_finalize}

        def decide_node(state: _GraphState) -> dict[str, Any]:
            progress("finalizing" if state.get("must_finalize") else "reading")
            model_context = context.model_context(state.get("plan"))
            model_context["tools"] = tools.schemas() if not state.get("must_finalize") else []
            model_context["tool_results"] = state.get("tool_results", [])
            try:
                decision = session.decide(request, model_context, must_finalize=bool(state.get("must_finalize")))
            except Exception as exc:
                if getattr(exc, "code", None) in {"provider_unavailable", "pageindex_unavailable", "stale_revision"}:
                    raise
                decision = self._repair(session, "decision", exc)
            if not isinstance(decision, Decision):
                raise ResearchContractError("invalid_model_output", "The model returned an invalid decision.")
            if decision.final_answer is not None:
                context.covered_aspects = list(decision.final_answer.covered_aspects)
                context.missing_aspects = list(decision.final_answer.missing_aspects)
                context.conflicts = list(decision.final_answer.unresolved_conflicts)
            if state.get("must_finalize") and decision.action == "tool":
                decision = Decision(
                    action="answer",
                    final_answer=FinalAnswer(
                        status="insufficient_evidence",
                        limitations=["The research action limit was reached before evidence was sufficient."],
                        missing_aspects=["additional evidence"],
                    ),
                )
            return {"decision": decision}

        def execute_node(state: _GraphState) -> dict[str, Any]:
            decision = state.get("decision")
            if decision is None or decision.action != "tool":
                return {"tool_results": []}
            results: list[dict[str, Any]] = []
            for call in decision.tool_calls:
                if context.action_count >= self.max_actions:
                    break
                context.action_count += 1
                results.append(
                    self._execute_tool(
                        tools, call.name, call.arguments, session, context=context
                    )
                )
                if results[-1].get("made_progress") is True or results[-1].get("observations"):
                    context.no_progress_count = 0
                else:
                    context.no_progress_count += 1
            return {"tool_results": results}

        def limits_node(_state: _GraphState) -> dict[str, Any]:
            must_finalize = context.action_count >= self.max_actions or context.no_progress_count >= self.max_no_progress_actions
            return {"must_finalize": must_finalize}

        def validate_node(state: _GraphState) -> dict[str, Any]:
            clarification = state.get("clarification")
            if clarification is not None:
                return {"result": TurnResult(outcome="clarification_required", assistant_content=clarification.question, stop_reason="clarification_required", observed_revisions=context.refs.pinned_revisions)}
            decision = state.get("decision")
            if decision is None or decision.final_answer is None:
                raise ResearchContractError("invalid_model_output", "The model did not return a final answer.")
            answer = decision.final_answer
            citations: list[CitationSnapshot] = []
            if answer.status == "answered":
                if not answer.answer_blocks:
                    raise ResearchContractError("invalid_model_output", "An answered result requires answer blocks.")
                registry = CitationRegistry(context.observations)
                rendered: list[str] = []
                citation_ids: set[str] = set()
                for block in answer.answer_blocks:
                    clean_text, evidence_ids = normalize_answer_evidence(
                        block.text, block.evidence_ids, context.observations
                    )
                    if not clean_text:
                        raise ResearchContractError(
                            "invalid_model_output",
                            "An answer block became empty after citation normalization.",
                        )
                    block_citations = registry.citations_for(evidence_ids)
                    for citation in block_citations:
                        if citation.citation_id not in citation_ids:
                            citation_ids.add(citation.citation_id)
                            citations.append(citation)
                    markers = " ".join(f"[{citation.citation_id}]" for citation in block_citations)
                    rendered.append(f"{clean_text} {markers}".strip())
                content = "\n\n".join(rendered)
                outcome = "answered"
            else:
                content = "Evidence was not sufficient to answer this question."
                if answer.limitations:
                    content += "\n\n" + " ".join(answer.limitations)
                outcome = "insufficient_evidence"
            return {"result": TurnResult(outcome=outcome, assistant_content=content, citations=citations, limitations=answer.limitations, stop_reason="research_complete", observed_revisions=context.refs.pinned_revisions)}

        def after_plan(state: _GraphState) -> str:
            return "validate" if state.get("clarification") is not None else "bootstrap"

        def after_decide(state: _GraphState) -> str:
            decision = state.get("decision")
            if decision is not None and decision.action == "tool" and not state.get("must_finalize"):
                return "execute"
            return "validate"

        def after_limits(state: _GraphState) -> str:
            return "decide"

        graph = StateGraph(_GraphState)
        graph.add_node("plan_or_clarify", plan_node)
        graph.add_node("bootstrap_search", bootstrap_node)
        graph.add_node("decide", decide_node)
        graph.add_node("execute_tools_serially", execute_node)
        graph.add_node("update_limits", limits_node)
        graph.add_node("validate_result", validate_node)
        graph.set_entry_point("plan_or_clarify")
        graph.add_conditional_edges("plan_or_clarify", after_plan, {"bootstrap": "bootstrap_search", "validate": "validate_result"})
        graph.add_edge("bootstrap_search", "decide")
        graph.add_conditional_edges("decide", after_decide, {"execute": "execute_tools_serially", "validate": "validate_result"})
        graph.add_edge("execute_tools_serially", "update_limits")
        graph.add_conditional_edges("update_limits", after_limits, {"decide": "decide"})
        graph.add_edge("validate_result", END)
        try:
            final_state = graph.compile().invoke({"context": context, "must_finalize": False})
            result = final_state.get("result")
            if not isinstance(result, TurnResult):
                raise ResearchContractError("invalid_model_output", "The research graph returned no result.")
            progress("completed")
            return result
        finally:
            close = getattr(session, "close", None)
            if callable(close):
                close()

    @staticmethod
    def _repair(session: ModelTurnSession, operation: str, error: Exception) -> Any:
        repair = getattr(session, "repair_structured_output", None)
        if not callable(repair):
            raise ResearchContractError("invalid_model_output", "The model returned invalid structured output.") from error
        try:
            return repair(operation, str(error))
        except Exception as repair_error:
            raise ResearchContractError("invalid_model_output", "The model returned invalid structured output.") from repair_error

    @staticmethod
    def _execute_tool(
        tools: ResearchTools,
        name: str,
        arguments: Mapping[str, Any],
        session: ModelTurnSession,
        *,
        context: ResearchContext | None = None,
    ) -> dict[str, Any]:
        try:
            result = tools.execute(name, arguments)
        except ResearchContractError as exc:
            if exc.code == "stale_revision":
                raise
            result = {
                "error": {"code": exc.code, "message": exc.public_message},
                "made_progress": False,
            }
            if context is not None:
                context.record_tool_result(name, result)
            return result
        images = result.pop("images", []) if isinstance(result, dict) else []
        sanitized_images: list[dict[str, Any]] = []
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, Mapping):
                    continue
                attachment_ref = image.get("attachment_ref")
                media_type = image.get("media_type")
                data_base64 = image.get("data_base64")
                if isinstance(attachment_ref, str) and isinstance(media_type, str) and isinstance(data_base64, str):
                    add_attachment = getattr(session, "add_attachment", None)
                    if callable(add_attachment):
                        add_attachment(attachment_ref, media_type, data_base64)
                    sanitized_images.append({"attachment_ref": attachment_ref, "media_type": media_type})
        if sanitized_images:
            result["images"] = sanitized_images
        if context is not None:
            context.record_tool_result(name, result)
        return result


__all__ = ["ResearchTurnRunner"]

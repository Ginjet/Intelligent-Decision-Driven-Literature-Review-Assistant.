"""One synchronous LangGraph for a single evidence-bounded turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import re
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

from ..domain import CitationSnapshot, TurnRequest, TurnResult
from ..ports import ModelTurnSession, PageIndexResearchView, ProgressCallback, ProgressEvent
from .contracts import Clarification, Decision, FinalAnswer, QueryPlan
from .state import (
    CitationRegistry,
    ResearchContext,
    ResearchContractError,
    normalize_answer_evidence,
)
from .tools import ResearchTools


_EXPLICIT_PAGE_RE = re.compile(r"\b(?:physical\s+)?page\s+(\d+)\b", re.IGNORECASE)


def _emit(progress: ProgressCallback, kind: str, message: str) -> None:
    progress(ProgressEvent(kind=kind, message=message))


def _page_labels(
    context: ResearchContext | None, page_ids: object
) -> tuple[str, list[int]]:
    if context is None or not isinstance(page_ids, list):
        return "", []
    labels: list[str] = []
    pages: list[int] = []
    for page_id in page_ids:
        if not isinstance(page_id, str):
            continue
        ref = context.page_refs.get(page_id)
        if not isinstance(ref, Mapping):
            continue
        physical_page = ref.get("physical_page")
        if not isinstance(physical_page, int):
            continue
        pages.append(physical_page)
        labels.append(
            f"{context.document_name(str(ref.get('doc_id', 'document')))} 第 {physical_page} 页"
        )
    return "、".join(labels), pages


def _tool_start_message(
    name: str, arguments: Mapping[str, Any], context: ResearchContext | None
) -> str:
    if name == "search_documents":
        return f"正在查询：{str(arguments.get('query', '')).strip()}"
    if name == "inspect_more_candidates":
        return f"正在扩大候选范围：再检查 {arguments.get('count', 0)} 个候选"
    if name == "read_node_evidence":
        values = arguments.get("candidate_ids")
        count = len(values) if isinstance(values, list) else 0
        return f"正在读取 {count} 个候选节点的文本和页面证据"
    if name == "read_node_descriptors":
        values = arguments.get("candidate_ids")
        count = len(values) if isinstance(values, list) else 0
        return f"正在检查 {count} 个候选节点的摘要和图表线索"
    if name == "read_document_tree":
        doc_id = arguments.get("doc_id", "document")
        document_name = context.document_name(str(doc_id)) if context else str(doc_id)
        return f"正在查看文档结构：{document_name}"
    if name == "read_node_guide":
        return "正在检查候选节点的父子结构"
    if name == "explore_page_window":
        return "正在查找候选节点附近的页面"
    if name == "view_pages":
        labels, _pages = _page_labels(context, arguments.get("page_ids"))
        return f"正在阅读视觉证据：{labels or '候选页面'}"
    if name == "view_assets":
        values = arguments.get("asset_ids")
        count = len(values) if isinstance(values, list) else 0
        return f"正在阅读提取的图表或图片证据：{count} 项"
    return "正在执行研究步骤"


def _tool_result_message(
    name: str, result: Mapping[str, Any], context: ResearchContext
) -> tuple[str, str]:
    error = result.get("error")
    if isinstance(error, Mapping):
        return "error", "这一步没有获得新证据，正在调整研究范围"

    if name == "search_documents":
        visible = result.get("candidate_ids")
        total = result.get("candidate_pool_size", len(visible) if isinstance(visible, list) else 0)
        return "checkpoint", f"已找到 {len(visible) if isinstance(visible, list) else 0} 个候选节点，候选池共 {total} 个"
    if name == "inspect_more_candidates":
        candidates = result.get("candidates")
        remaining = result.get("remaining", 0)
        return "checkpoint", f"已新增 {len(candidates) if isinstance(candidates, list) else 0} 个候选，剩余 {remaining} 个待检查"
    if name == "read_node_descriptors":
        descriptors = result.get("descriptors")
        return "checkpoint", f"已读取 {len(descriptors) if isinstance(descriptors, list) else 0} 个节点摘要和视觉线索"
    if name == "read_node_guide":
        return "checkpoint", "已完成一轮节点层级核对"
    if name == "read_document_tree":
        return "checkpoint", "已完成一轮文档结构核对"
    if name == "explore_page_window":
        page_ids = result.get("page_ids")
        return "checkpoint", f"已发现 {len(page_ids) if isinstance(page_ids, list) else 0} 个相邻页面候选"
    if name == "view_pages":
        images = result.get("images")
        message = f"已获得 {len(images) if isinstance(images, list) else 0} 条视觉证据"
        return "evidence", message
    if name == "view_assets":
        images = result.get("images")
        message = f"已获得 {len(images) if isinstance(images, list) else 0} 条图像或表格证据"
        return "evidence", message
    if name == "read_node_evidence":
        observations = result.get("observations")
        count = len(observations) if isinstance(observations, list) else 0
        return "evidence", f"已读取 {count} 条可引用证据"
    return "checkpoint", "已完成当前研究步骤"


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

    def run(self, request: TurnRequest, progress: ProgressCallback | None = None) -> TurnResult:
        session = self.session_factory()
        context = ResearchContext.create(request)
        tools = ResearchTools(self.view, context, vision=bool(getattr(session, "vision", False)))
        context.vision_enabled = tools.vision
        progress = progress or (lambda _event: None)
        set_retry_callback = getattr(session, "set_retry_callback", None)
        if callable(set_retry_callback):
            set_retry_callback(
                lambda attempt, total: _emit(
                    progress,
                    "action",
                    f"模型调用失败，正在重试（第 {attempt}/{total} 次）",
                )
            )

        def plan_node(state: _GraphState) -> dict[str, Any]:
            _emit(progress, "phase", "正在理解问题并制定研究计划")
            try:
                response = session.plan_or_clarify(request)
            except Exception as exc:
                if getattr(exc, "code", None) in {"provider_unavailable", "pageindex_unavailable", "stale_revision"}:
                    raise
                response = self._repair(session, "plan", exc)
            if isinstance(response, Clarification):
                _emit(progress, "checkpoint", "问题需要先澄清，暂时无法开始检索")
                return {"clarification": response}
            if not isinstance(response, QueryPlan):
                raise ResearchContractError("invalid_model_output", "The model returned an invalid research plan.")
            _emit(
                progress,
                "checkpoint",
                f"研究目标已拆分为 {len(response.required_aspects)} 个待核对方面",
            )
            return {"plan": response}

        def bootstrap_node(state: _GraphState) -> dict[str, Any]:
            _emit(progress, "phase", "正在准备初始检索")
            plan = state.get("plan")
            if plan is None:
                raise ResearchContractError("invalid_model_output", "A research plan is required.")
            context.action_count += 1
            result = self._execute_tool(
                tools,
                "search_documents",
                {"query": plan.standalone_query},
                session,
                context=context,
                progress=progress,
            )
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
                        progress=progress,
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
                    progress=progress,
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
                            progress=progress,
                        )
                    )
            context.no_progress_count = 0 if result.get("candidate_ids") else 1
            must_finalize = (
                context.action_count >= self.max_actions
                or context.no_progress_count >= self.max_no_progress_actions
            )
            return {"tool_results": tool_results, "must_finalize": must_finalize}

        def decide_node(state: _GraphState) -> dict[str, Any]:
            _emit(
                progress,
                "phase",
                "正在核对信息是否足够，准备收尾"
                if state.get("must_finalize")
                else "正在判断还需要查询什么信息",
            )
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
            if decision.action == "tool":
                _emit(progress, "checkpoint", "证据仍需补充，继续核查相关信息")
            elif decision.final_answer is not None and decision.final_answer.status == "answered":
                _emit(progress, "checkpoint", "信息已收集完成，准备组织答案")
            else:
                _emit(progress, "checkpoint", "当前证据不足，准备说明限制")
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
                        tools,
                        call.name,
                        call.arguments,
                        session,
                        context=context,
                        progress=progress,
                    )
                )
                if results[-1].get("made_progress") is True or results[-1].get("observations"):
                    context.no_progress_count = 0
                else:
                    context.no_progress_count += 1
            return {"tool_results": results}

        def limits_node(_state: _GraphState) -> dict[str, Any]:
            must_finalize = context.action_count >= self.max_actions or context.no_progress_count >= self.max_no_progress_actions
            if must_finalize:
                _emit(progress, "checkpoint", "已达到研究边界，正在收尾")
            return {"must_finalize": must_finalize}

        def validate_node(state: _GraphState) -> dict[str, Any]:
            clarification = state.get("clarification")
            if clarification is not None:
                return {"result": TurnResult(outcome="clarification_required", assistant_content=clarification.question, stop_reason="clarification_required", observed_revisions=context.refs.pinned_revisions)}
            decision = state.get("decision")
            if decision is None or decision.final_answer is None:
                raise ResearchContractError("invalid_model_output", "The model did not return a final answer.")
            _emit(progress, "output", "现在输出结果")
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
            _emit(progress, "complete", "研究完成")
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
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        if progress is not None:
            _emit(progress, "action", _tool_start_message(name, arguments, context))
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
            if progress is not None:
                _emit(progress, "error", "这一步没有获得新证据，正在调整研究范围")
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
            kind, message = _tool_result_message(name, result, context)
            if progress is not None:
                _emit(progress, kind, message)
        return result


__all__ = ["ResearchTurnRunner"]

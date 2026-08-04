"""One synchronous LangGraph for a single autonomous evidence-bounded turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

from ..domain import CitationSnapshot, TurnRequest, TurnResult
from ..ports import ModelTurnSession, PageIndexResearchView, ProgressCallback, ProgressEvent
from .contracts import Clarification, Decision, FinalAnswer, ToolResult
from .state import CitationRegistry, ResearchContext, ResearchContractError, normalize_answer_evidence
from .tools import ResearchTools


def _emit(
    progress: ProgressCallback,
    kind: str,
    message: str,
    *,
    tool_name: str | None = None,
    effect: Mapping[str, Any] | None = None,
    handle_kinds: tuple[str, ...] = (),
    observation_count: int = 0,
    budget: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    retryable: bool | None = None,
) -> None:
    progress(
        ProgressEvent(
            kind=kind,
            message=message,
            tool_name=tool_name,
            effect=effect,
            handle_kinds=handle_kinds,
            observation_count=observation_count,
            budget=budget,
            error_code=error_code,
            retryable=retryable,
        )
    )


def _tool_start_message(name: str) -> str:
    return {
        "search": "正在发现相关文档位置",
        "inspect": "正在检查文档导航信息",
        "read_text": "正在读取原文证据",
        "locate_page": "正在定位物理页面",
        "view_page": "正在读取页面视觉证据",
        "view_asset": "正在读取图像或表格视觉证据",
    }.get(name, "正在执行研究步骤")


def _budget_result(objective: str, code: str, message: str) -> dict[str, Any]:
    return ToolResult(
        objective=objective,
        status="blocked",
        error={"code": code, "message": message, "retryable": False},
    ).model_dump(mode="json")


class _GraphState(TypedDict):
    context: ResearchContext
    decision: NotRequired[Decision | None]
    clarification: NotRequired[Clarification | None]
    result: NotRequired[TurnResult]


class ResearchTurnRunner:
    def __init__(
        self,
        view: PageIndexResearchView,
        session_factory: Callable[[], ModelTurnSession],
        *,
        max_actions: int | None = None,
        max_no_progress_actions: int | None = None,
        max_visual_actions: int | None = None,
        max_tool_calls: int | None = None,
        max_vision_calls: int | None = None,
    ) -> None:
        self.view = view
        self.session_factory = session_factory
        self.max_actions = max_tool_calls if max_tool_calls is not None else max_actions
        self.max_no_progress_actions = max_no_progress_actions
        self.max_visual_actions = max_vision_calls if max_vision_calls is not None else max_visual_actions

    def run(self, request: TurnRequest, progress: ProgressCallback | None = None) -> TurnResult:
        session = self.session_factory()
        context = ResearchContext.create(request)
        if self.max_actions is not None:
            context.budget.max_tool_calls = self.max_actions
        if self.max_no_progress_actions is not None:
            context.budget.max_no_progress = self.max_no_progress_actions
        if self.max_visual_actions is not None:
            context.budget.max_vision_calls = self.max_visual_actions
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

        def decide_node(_state: _GraphState) -> dict[str, Any]:
            must_finalize = context.budget.requires_finalization
            _emit(progress, "phase", "正在判断下一项研究动作" if not must_finalize else "正在收敛研究结果")
            try:
                decision = session.decide(
                    request,
                    context.model_context(),
                    tools=() if must_finalize else tools.schemas(),
                    must_finalize=must_finalize,
                )
            except Exception as exc:
                if getattr(exc, "code", None) in {"provider_unavailable", "pageindex_unavailable", "stale_revision"}:
                    raise
                decision = self._repair(session, "decision", exc)
            if not isinstance(decision, Decision):
                raise ResearchContractError("invalid_model_output", "The model returned an invalid decision.", status="error")
            if must_finalize and decision.action != "answer":
                decision = Decision(
                    action="answer",
                    final_answer=FinalAnswer(
                        status="insufficient_evidence",
                        limitations=[
                            context.budget.stop_reason or "The research boundary was reached before evidence was sufficient."
                        ],
                        missing_aspects=["additional evidence"],
                    ),
                )
            if decision.action == "tool":
                _emit(progress, "checkpoint", "模型选择继续获取证据")
            elif decision.action == "clarify":
                _emit(progress, "checkpoint", "问题需要补充澄清")
            elif decision.final_answer and decision.final_answer.status == "answered":
                _emit(progress, "checkpoint", "模型选择基于当前证据回答")
            else:
                _emit(progress, "checkpoint", "模型选择说明证据限制")
            return {"decision": decision}

        def execute_node(state: _GraphState) -> dict[str, Any]:
            decision = state.get("decision")
            if decision is None or decision.action != "tool":
                return {}
            # Handles returned by this response are intentionally unavailable to
            # later calls in the same response; the next Decision sees them.
            available_handles = {
                item["handle"]
                for item in context.model_context()["research_state"]["handles"]
                if isinstance(item, Mapping) and isinstance(item.get("handle"), str)
            }
            for call in decision.tool_calls:
                objective = str(call.arguments.get("objective", "research objective"))
                requested_handles = call.arguments.get("handles")
                if isinstance(requested_handles, list) and any(
                    isinstance(item, str)
                    and item not in available_handles
                    and context.handles.has(item)
                    for item in requested_handles
                ):
                    result = _budget_result(
                        objective,
                        "dependency_requires_next_decision",
                        "A handle created by another call must be used in the next decision.",
                    )
                    context.record_tool_result(result)
                    context.budget.record(result["status"], result.get("effect"))
                    _emit(progress, "error", "这一步依赖刚获得的定位信息，将在下一轮决策")
                    continue
                if not context.budget.consume(call.name):
                    result = _budget_result(
                        objective,
                        context.budget.stop_reason or "budget_exhausted",
                        "The research budget does not allow another tool call.",
                    )
                    context.record_tool_result(result)
                    _emit(progress, "error", "研究预算已达到边界")
                    break
                _emit(progress, "action", _tool_start_message(call.name))
                try:
                    result = tools.execute(call.name, call.arguments)
                except ResearchContractError as exc:
                    if exc.code == "stale_revision":
                        raise
                    result = _budget_result(objective, exc.code, exc.public_message)
                context.record_tool_result(result)
                context.budget.record(str(result.get("status", "error")), result.get("effect"))
                self._sync_attachments(context, session)
                effect = result.get("effect") if isinstance(result.get("effect"), Mapping) else {}
                if effect.get("new_observations", 0):
                    event_kind = "evidence"
                    event_message = "已获得新的可引用证据"
                elif effect.get("new_navigation", 0) or effect.get("new_actionable_handles", 0):
                    event_kind = "checkpoint"
                    event_message = "已获得新的文档导航信息"
                else:
                    event_kind = "error"
                    event_message = "这一步没有获得新进展，模型将重新判断"
                _emit(
                    progress,
                    event_kind,
                    event_message,
                    tool_name=call.name,
                    effect={
                        key: value
                        for key, value in effect.items()
                        if key == "kind" or (key.startswith("new_") and isinstance(value, int))
                    },
                    handle_kinds=tuple(
                        str(item.get("kind"))
                        for item in result.get("handles", [])
                        if isinstance(item, Mapping) and isinstance(item.get("kind"), str)
                    ),
                    observation_count=int(effect.get("new_observations", 0) or 0),
                    budget=context.budget.context(),
                    error_code=str(result["error"].get("code")) if isinstance(result.get("error"), Mapping) else None,
                    retryable=bool(result["error"].get("retryable")) if isinstance(result.get("error"), Mapping) else None,
                )
                if context.budget.requires_finalization:
                    break
            return {}

        def validate_node(state: _GraphState) -> dict[str, Any]:
            decision = state.get("decision")
            if decision is None:
                raise ResearchContractError("invalid_model_output", "The research graph returned no decision.", status="error")
            if decision.action == "clarify":
                clarification = decision.clarification
                assert clarification is not None
                return {
                    "result": TurnResult(
                        outcome="clarification_required",
                        assistant_content=clarification.question,
                        stop_reason="clarification_required",
                        observed_revisions=context.refs.pinned_revisions,
                    )
                }
            answer = decision.final_answer
            if answer is None:
                raise ResearchContractError("invalid_model_output", "The model did not return a final answer.", status="error")
            _emit(progress, "output", "现在输出结果")
            citations: list[CitationSnapshot] = []
            rendered: list[str] = []
            if answer.status == "answered":
                citation_registry = CitationRegistry(context.observations)
                seen_citations: set[str] = set()
                for block in answer.answer_blocks:
                    if block.claim_type == "history_recall":
                        if any(item not in context.history_message_ids for item in block.history_message_ids):
                            raise ResearchContractError(
                                "invalid_model_output",
                                "The answer cited a history message outside the current context projection.",
                                status="error",
                            )
                        rendered.append(block.text.strip())
                        continue
                    clean_text, evidence_ids = normalize_answer_evidence(
                        block.text, block.evidence_ids, context.observations
                    )
                    if not clean_text:
                        raise ResearchContractError("invalid_model_output", "An answer block is empty.", status="error")
                    block_citations = citation_registry.citations_for(evidence_ids)
                    for citation in block_citations:
                        if citation.citation_id not in seen_citations:
                            seen_citations.add(citation.citation_id)
                            citations.append(citation)
                    markers = " ".join(f"[{citation.citation_id}]" for citation in block_citations)
                    rendered.append(f"{clean_text} {markers}".strip())
                if not rendered:
                    raise ResearchContractError("invalid_model_output", "An answered result requires answer blocks.", status="error")
                content = "\n\n".join(rendered)
                outcome = "answered"
            else:
                content = "Evidence was not sufficient to answer this question."
                if answer.limitations:
                    content += "\n\n" + " ".join(answer.limitations)
                if answer.missing_aspects:
                    content += "\n\nMissing evidence: " + "; ".join(answer.missing_aspects)
                outcome = "insufficient_evidence"
            stop_reason = context.budget.stop_reason or (
                "insufficient_evidence" if outcome == "insufficient_evidence" else "research_complete"
            )
            return {
                "result": TurnResult(
                    outcome=outcome,
                    assistant_content=content,
                    citations=citations,
                    limitations=answer.limitations,
                    stop_reason=stop_reason,
                    observed_revisions=context.refs.pinned_revisions,
                )
            }

        def after_decide(state: _GraphState) -> str:
            decision = state.get("decision")
            if decision is not None and decision.action == "tool" and not context.budget.requires_finalization:
                return "execute"
            return "validate"

        graph = StateGraph(_GraphState)
        graph.add_node("decide", decide_node)
        graph.add_node("execute_tools_serially", execute_node)
        graph.add_node("validate_result", validate_node)
        graph.set_entry_point("decide")
        graph.add_conditional_edges("decide", after_decide, {"execute": "execute_tools_serially", "validate": "validate_result"})
        graph.add_edge("execute_tools_serially", "decide")
        graph.add_edge("validate_result", END)
        try:
            final_state = graph.compile().invoke({"context": context})
            result = final_state.get("result")
            if not isinstance(result, TurnResult):
                raise ResearchContractError("invalid_model_output", "The research graph returned no result.", status="error")
            _emit(progress, "complete", "研究完成")
            return result
        finally:
            context.attachments.clear()
            close = getattr(session, "close", None)
            if callable(close):
                close()

    @staticmethod
    def _sync_attachments(context: ResearchContext, session: ModelTurnSession) -> None:
        add_attachment = getattr(session, "add_attachment", None)
        if not callable(add_attachment):
            return
        for item in context.attachments.items.values():
            add_attachment(item.attachment_ref, item.media_type, item.data_base64)

    @staticmethod
    def _repair(session: ModelTurnSession, operation: str, error: Exception) -> Any:
        repair = getattr(session, "repair_structured_output", None)
        if not callable(repair):
            raise ResearchContractError("invalid_model_output", "The model returned invalid structured output.", status="error") from error
        raw_output = getattr(error, "raw_output", None)
        try:
            return repair(operation, raw_output if raw_output is not None else str(error))
        except Exception as repair_error:
            raise ResearchContractError("invalid_model_output", "The model returned invalid structured output.", status="error") from repair_error


__all__ = ["ResearchTurnRunner"]

"""One synchronous LangGraph for a single autonomous evidence-bounded turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph
from pydantic import ValidationError

from ..domain import CitationSnapshot, TurnRequest, TurnResult
from ..model_contracts import ModelStepInput, ModelToolOutput
from ..ports import ModelTurnSession, PageIndexResearchView, ProgressCallback, ProgressEvent
from ..trace import record_agent_event
from ..diagnostics import log_exception
from .contracts import Clarification, Decision, FinalAnswer, RequestClarificationArguments, SubmitAnswerArguments, ToolResult
from .checkpoint import RecoveryContext
from .state import CitationRegistry, ResearchContext, ResearchContractError, derive_research_status, normalize_answer_evidence
from .tools import ResearchTools


def _safe_validation_details(error: ValidationError, *, stage: str) -> dict[str, Any]:
    """Expose every schema violation without echoing model-supplied values."""

    errors: list[dict[str, Any]] = []
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        location = item.get("loc", ())
        path = [str(part) for part in location] if isinstance(location, tuple) else []
        errors.append(
            {
                "type": str(item.get("type", "validation_error")),
                "path": path,
                "message": str(item.get("msg", "Invalid value."))[:500],
            }
        )
    return {
        "code": "invalid_terminal_submission",
        "stage": stage,
        "errors": errors or [{"type": "validation_error", "path": [], "message": "Invalid terminal submission."}],
    }


def _safe_contract_details(code: str, message: str, *, stage: str) -> dict[str, Any]:
    return {
        "code": code,
        "stage": stage,
        "errors": [{"type": code, "path": [], "message": message[:500]}],
    }


def _emit(
    progress: ProgressCallback,
    kind: str,
    message: str,
    *,
    tool_name: str | None = None,
    objective: str | None = None,
    locator: Mapping[str, Any] | None = None,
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
            objective=objective,
            locator=locator,
            effect=effect,
            handle_kinds=handle_kinds,
            observation_count=observation_count,
            budget=budget,
            error_code=error_code,
            retryable=retryable,
        )
    )


def _event_objective(arguments: Mapping[str, Any]) -> str | None:
    value = arguments.get("objective")
    if not isinstance(value, str) or not value.strip():
        return None
    return " ".join(value.split())[:240]


def _public_locator(
    context: ResearchContext,
    *,
    arguments: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Project document coordinates without exposing handles, node IDs, or text."""

    refs: list[Mapping[str, Any]] = []
    source_kinds: list[str] = []
    if arguments is not None:
        handles = arguments.get("handles")
        if isinstance(handles, list):
            try:
                refs.extend(record.ref for record in context.handles.resolve_many(handles))
            except Exception:
                pass
        direct = {
            key: arguments[key]
            for key in ("doc_id", "physical_page", "start_line", "end_line", "asset_id")
            if arguments.get(key) is not None
        }
        if direct:
            refs.append(direct)
    if result is not None:
        observations = result.get("observations")
        if isinstance(observations, list):
            for observation in observations[:16]:
                if not isinstance(observation, Mapping):
                    continue
                source_ref = observation.get("source_ref")
                if isinstance(source_ref, Mapping):
                    refs.append(source_ref)
                source_kind = observation.get("source_kind")
                if isinstance(source_kind, str) and source_kind not in source_kinds:
                    source_kinds.append(source_kind)
        handles = result.get("handles")
        if isinstance(handles, list):
            for handle in handles[:16]:
                if isinstance(handle, Mapping) and isinstance(handle.get("ref"), Mapping):
                    refs.append(handle["ref"])

    documents: list[str] = []
    pages: list[int] = []
    line_ranges: list[dict[str, int]] = []
    for ref in refs:
        doc_id = ref.get("doc_id")
        if isinstance(doc_id, str):
            name = context.document_name(doc_id)
            if name not in documents:
                documents.append(name)
        page = ref.get("physical_page")
        if isinstance(page, int) and page > 0 and page not in pages:
            pages.append(page)
        start_line = ref.get("start_line")
        end_line = ref.get("end_line")
        if isinstance(start_line, int) and isinstance(end_line, int) and start_line > 0 and end_line >= start_line:
            line_range = {"start": start_line, "end": end_line}
            if line_range not in line_ranges:
                line_ranges.append(line_range)

    locator: dict[str, Any] = {}
    if documents:
        locator["documents"] = documents[:3]
    if pages:
        locator["pages"] = sorted(pages)[:8]
    if line_ranges:
        locator["lineRanges"] = line_ranges[:8]
    if source_kinds:
        locator["sourceKinds"] = source_kinds[:4]
    return locator or None


def _locator_suffix(locator: Mapping[str, Any] | None) -> str:
    if not locator:
        return ""
    parts: list[str] = []
    documents = locator.get("documents")
    if isinstance(documents, list) and documents:
        parts.append(str(documents[0]))
    pages = locator.get("pages")
    if isinstance(pages, list) and pages:
        parts.append("第 " + ", ".join(str(item) for item in pages[:3]) + " 页")
    ranges = locator.get("lineRanges")
    if isinstance(ranges, list) and ranges:
        first = ranges[0]
        if isinstance(first, Mapping):
            parts.append(f"第 {first.get('start')}-{first.get('end')} 行")
    return f"（{' · '.join(parts)}）" if parts else ""


def _tool_start_message(name: str, objective: str | None = None, locator: Mapping[str, Any] | None = None) -> str:
    labels = {
        "search": "正在查找",
        "continue_result": "正在展开检索结果",
        "inspect": "正在梳理文档结构",
        "read_text": "正在读取原文",
        "locate_page": "正在定位页面",
        "view_page": "正在查看页面视觉信息",
        "view_asset": "正在查看图像或表格",
        "manage_research_ledger": "正在整理研究问题清单",
        "record_visual_findings": "正在整理视觉发现",
    }
    label = labels.get(name, "正在执行研究步骤")
    if objective:
        return f"{label}：{objective}{_locator_suffix(locator)}"
    return {
        "search": "正在发现相关文档位置",
        "inspect": "正在检查文档导航信息",
        "read_text": "正在读取原文证据",
        "locate_page": "正在定位物理页面",
        "view_page": "正在读取页面视觉证据",
        "view_asset": "正在读取图像或表格视觉证据",
    }.get(name, "正在执行研究步骤")


def _tool_result_message(observation_count: int, effect: Mapping[str, Any], error_code: str | None) -> str:
    if observation_count:
        return f"已获得 {observation_count} 条可引用证据"
    if any(isinstance(effect.get(key), int) and effect.get(key, 0) > 0 for key in ("new_navigation", "new_actionable_handles")):
        return "已定位到新的文档位置，准备继续读取"
    if error_code:
        return "这一步没有成功，研究路径将根据错误调整"
    if effect:
        return "研究动作已处理，正在评估下一步"
    return "这一步没有获得新进展，正在重新判断"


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

    def run(
        self,
        request: TurnRequest,
        progress: ProgressCallback | None = None,
        *,
        restored_context: ResearchContext | None = None,
        recovery_context: RecoveryContext | Mapping[str, Any] | None = None,
        hooks: Any | None = None,
    ) -> TurnResult:
        try:
            session = self.session_factory()
            if callable(getattr(session, "next_step", None)):
                return self._run_function_loop(
                    request,
                    progress,
                    session,
                    restored_context=restored_context,
                    recovery_context=recovery_context,
                    hooks=hooks,
                )
            return self._run_legacy(
                request,
                progress,
                session,
                restored_context=restored_context,
                recovery_context=recovery_context,
                hooks=hooks,
            )
        except Exception as exc:
            log_exception("pageindex_agent.research", "research runner failed", exc, turn_id=request.turn_id)
            raise

    @staticmethod
    def _assert_attempt_active(hooks: Any | None, stage: str) -> None:
        callback = getattr(hooks, "assert_attempt_active", None)
        if callable(callback):
            callback(stage)

    @staticmethod
    def _commit_checkpoint(hooks: Any | None, boundary: str, context: ResearchContext) -> None:
        callback = getattr(hooks, "commit_checkpoint", None)
        if callable(callback):
            callback(boundary, context)

    @staticmethod
    def _record_internal_event(hooks: Any | None, kind: str, metadata: Mapping[str, Any]) -> None:
        callback = getattr(hooks, "record_internal_event", None)
        if callable(callback):
            callback(kind, metadata)

    def _run_legacy(
        self,
        request: TurnRequest,
        progress: ProgressCallback | None,
        session: ModelTurnSession,
        *,
        restored_context: ResearchContext | None = None,
        recovery_context: RecoveryContext | Mapping[str, Any] | None = None,
        hooks: Any | None = None,
    ) -> TurnResult:
        context = restored_context or ResearchContext.create(request)
        if self.max_actions is not None:
            context.budget.max_evidence_actions = self.max_actions
        if self.max_no_progress_actions is not None:
            context.budget.max_no_progress = self.max_no_progress_actions
        tools = ResearchTools(self.view, context, vision=bool(getattr(session, "vision", False)))
        context.vision_enabled = tools.vision
        self._commit_checkpoint(hooks, "initial", context)
        progress = progress or (lambda _event: None)
        set_retry_callback = getattr(session, "set_retry_callback", None)
        if callable(set_retry_callback):
            set_retry_callback(
                lambda attempt, total, classification="transient": _emit(
                    progress,
                    "action",
                    f"模型调用失败，正在重试（第 {attempt}/{total} 次）",
                )
            )

        def decide_node(_state: _GraphState) -> dict[str, Any]:
            must_finalize = context.budget.requires_finalization
            if must_finalize:
                context.control.enter_finalization(context.budget.stop_reason)
            _emit(progress, "phase", "正在判断下一项研究动作" if not must_finalize else "正在收敛研究结果")
            try:
                decision = session.decide(
                    request,
                    context.model_context(),
                    tools=tools.schemas(finalization=must_finalize),
                    must_finalize=must_finalize,
                )
            except Exception as exc:
                if getattr(exc, "code", None) in {"provider_unavailable", "pageindex_unavailable", "stale_revision"}:
                    raise
                decision = self._repair(session, "decision", exc)
            if not isinstance(decision, Decision):
                raise ResearchContractError("invalid_model_output", "The model returned an invalid decision.", status="error")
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
            if context.control.finalization_entered:
                invalid_calls = [
                    call
                    for call in decision.tool_calls
                    if call.name not in {"manage_research_ledger", "record_visual_findings"}
                ]
                if invalid_calls:
                    raise ResearchContractError(
                        "invalid_model_output",
                        "Finalization only permits Research Ledger control calls before answer submission.",
                        status="error",
                    )
            control_calls = [
                call for call in decision.tool_calls
                if call.name in {"manage_research_ledger", "record_visual_findings"}
            ]
            if control_calls and len(decision.tool_calls) != 1:
                for call in decision.tool_calls:
                    result = _budget_result(
                        str(call.arguments.get("objective", "research objective")),
                        "control_call_must_be_exclusive",
                        "A ledger or visual control call must be the only call in a response.",
                    )
                    context.record_tool_result(result, source_call_id=call.call_id, research_item_ids=call.arguments.get("research_item_ids", []))
                    context.budget.record(result["status"], result.get("effect"))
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
                locator = _public_locator(context, arguments=call.arguments)
                _emit(
                    progress,
                    "action",
                    _tool_start_message(call.name, objective, locator),
                    tool_name=call.name,
                    objective=objective,
                    locator=locator,
                )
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
                    context.record_tool_result(result, source_call_id=call.call_id, research_item_ids=call.arguments.get("research_item_ids", []))
                    context.budget.record(result["status"], result.get("effect"))
                    _emit(
                        progress,
                        "error",
                        "这一步依赖刚获得的定位信息，将在下一轮决策",
                        tool_name=call.name,
                        objective=objective,
                        locator=locator,
                        error_code="dependency_requires_next_decision",
                    )
                    continue
                logical_key = tools.logical_operation_key(call.name, call.arguments)
                if not context.budget.try_consume(call.name, logical_key):
                    result = _budget_result(
                        objective,
                        context.budget.stop_reason or "budget_exhausted",
                        "The research budget does not allow another tool call.",
                    )
                    context.record_tool_result(result, source_call_id=call.call_id, research_item_ids=call.arguments.get("research_item_ids", []))
                    _emit(
                        progress,
                        "error",
                        "研究预算已达到边界",
                        tool_name=call.name,
                        objective=objective,
                        locator=locator,
                        error_code=context.budget.stop_reason,
                    )
                    break
                try:
                    result = tools.execute(call.name, call.arguments)
                except ResearchContractError as exc:
                    if exc.code == "stale_revision":
                        raise
                    result = _budget_result(objective, exc.code, exc.public_message)
                context.record_tool_result(result, source_call_id=call.call_id, research_item_ids=call.arguments.get("research_item_ids", []))
                context.budget.record(str(result.get("status", "error")), result.get("effect"))
                self._sync_attachments(context, session)
                context.mark_visual_source_shown(tuple(context.pending_visual_sources))
                effect = result.get("effect") if isinstance(result.get("effect"), Mapping) else {}
                observation_count = int(effect.get("new_observations", 0) or 0)
                locator = _public_locator(context, arguments=call.arguments, result=result)
                result_error = str(result["error"].get("code")) if isinstance(result.get("error"), Mapping) else None
                if observation_count:
                    event_kind = "evidence"
                    event_message = _tool_result_message(observation_count, effect, result_error)
                elif effect.get("new_navigation", 0) or effect.get("new_actionable_handles", 0):
                    event_kind = "checkpoint"
                    event_message = _tool_result_message(observation_count, effect, result_error)
                else:
                    event_kind = "error"
                    event_message = _tool_result_message(observation_count, effect, result_error)
                _emit(
                    progress,
                    event_kind,
                    event_message,
                    tool_name=call.name,
                    objective=objective,
                    locator=locator,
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
                    observation_count=observation_count,
                    budget=context.budget.context(),
                    error_code=result_error,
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
            try:
                submission = self._submission_from_legacy(answer)
                return {"result": self._finalize_submission(context, submission)}
            except ResearchContractError as exc:
                if context.control.finalization_entered or context.budget.requires_finalization:
                    self._record_terminal_failure(
                        context,
                        call_id="legacy_answer",
                        code=exc.code,
                        message=exc.public_message,
                        research_item_ids=[item.item_id for item in context.control.all_items()],
                    )
                    return {}
                raise

        def after_decide(state: _GraphState) -> str:
            decision = state.get("decision")
            if decision is not None and decision.action == "tool":
                return "execute"
            if decision is not None and decision.action == "clarify" and context.control.terminal_submission_failed:
                self._record_terminal_failure(
                    context,
                    call_id="legacy_clarification",
                    code="invalid_terminal_submission",
                    message="Clarification cannot replace a rejected terminal submission.",
                    research_item_ids=[item.item_id for item in context.control.all_items()],
                )
                return "decide"
            if decision is not None and decision.action == "clarify" and context.control.finalization_entered:
                self._record_terminal_failure(
                    context,
                    call_id="legacy_clarification",
                    code="invalid_terminal_submission",
                    message="Clarification is unavailable during finalization.",
                    research_item_ids=[item.item_id for item in context.control.all_items()],
                )
                return "decide"
            return "validate"

        graph = StateGraph(_GraphState)
        graph.add_node("decide", decide_node)
        graph.add_node("execute_tools_serially", execute_node)
        graph.add_node("validate_result", validate_node)
        graph.set_entry_point("decide")
        graph.add_conditional_edges("decide", after_decide, {"execute": "execute_tools_serially", "validate": "validate_result"})
        graph.add_edge("execute_tools_serially", "decide")
        graph.add_conditional_edges(
            "validate_result",
            lambda state: "decide" if "result" not in state else END,
            {"decide": "decide", END: END},
        )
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

    def _run_function_loop(
        self,
        request: TurnRequest,
        progress: ProgressCallback | None,
        session: ModelTurnSession,
        *,
        restored_context: ResearchContext | None = None,
        recovery_context: RecoveryContext | Mapping[str, Any] | None = None,
        hooks: Any | None = None,
    ) -> TurnResult:
        """Run the formal native-function protocol for one frozen turn."""

        progress = progress or (lambda _event: None)
        context = restored_context or ResearchContext.create(request)
        # Formal and legacy loops share the request's hard action boundaries.
        # Reaching the boundary switches the model to finalization, where
        # insufficient/blocked items can be closed with an explicit missing
        # explanation instead of retrying forever.
        if self.max_actions is not None:
            context.budget.max_evidence_actions = self.max_actions
        if self.max_no_progress_actions is not None:
            context.budget.max_no_progress = self.max_no_progress_actions
        tools = ResearchTools(self.view, context, vision=bool(getattr(session, "vision", False)), formal=True)
        context.vision_enabled = tools.vision
        terminal_tools = [self._submit_schema(), self._clarification_schema()]
        catalog = [*tools.schemas(), *terminal_tools]
        configure = getattr(session, "configure_turn", None)
        if callable(configure):
            configure(request, context.model_context(), tools=catalog)
        self._commit_checkpoint(hooks, "initial", context)
        set_retry_callback = getattr(session, "set_retry_callback", None)
        if callable(set_retry_callback):
            set_retry_callback(lambda attempt, total, classification="transient": _emit(progress, "action", f"模型调用失败，正在重试（第 {attempt}/{total} 次，{classification}）"))

        pending_outputs: list[ModelToolOutput] = []
        replay_offset = 0
        repair_attempts = 0
        recovery_emitted = False
        try:
            while True:
                self._assert_attempt_active(hooks, "before_model_request")
                temporary_images, shown_ids = self._pending_images(context)
                if context.context_budget.hard_exhausted_with_images(len(temporary_images)):
                    context.control.must_finalize = True
                    context.control.stop_reason = "context_limit"
                    return self._context_limit_result(context)
                if context.context_budget.must_finalize and not context.control.must_finalize and not temporary_images:
                    context.control.must_finalize = True
                    context.replay.append(
                        "ContextBudgetSoftLimit",
                        input_tokens=context.context_budget.input_tokens,
                        limit=min(
                            context.context_budget.continue_research_limit,
                            context.context_budget.turn_input_soft_limit,
                        ),
                    )
                must_finalize = context.control.must_finalize or context.budget.requires_finalization
                if must_finalize:
                    context.control.enter_finalization(context.control.stop_reason or context.budget.stop_reason)
                    self._commit_checkpoint(hooks, "finalization_entered", context)
                _emit(progress, "phase", "正在收敛研究结果" if must_finalize else "正在判断下一项研究动作")
                state_events = context.replay.since(replay_offset)
                replay_offset = len(context.replay.events)
                if recovery_context is not None and not recovery_emitted:
                    recovery = (
                        recovery_context.model_dump(mode="json")
                        if isinstance(recovery_context, RecoveryContext)
                        else dict(recovery_context)
                    )
                    state_events = (
                        *state_events,
                        {
                            "kind": "RecoveryContext",
                            "reason": str(recovery.get("reason", "error_recovery")),
                            "previous_error": recovery.get("previous_error"),
                        },
                    )
                    recovery_emitted = True
                operation = "protocol_repair" if repair_attempts else (
                    "finalization" if must_finalize else "visual_finding" if temporary_images else "research"
                )
                step_input = ModelStepInput(
                    operation=operation,
                    tool_outputs=tuple(pending_outputs),
                    state_events=state_events,
                    temporary_images=temporary_images,
                    must_finalize=must_finalize,
                )
                pending_outputs = []
                try:
                    step = session.next_step(step_input)
                except Exception as exc:
                    if getattr(exc, "code", None) in {"provider_unavailable", "model_unavailable"}:
                        raise
                    if repair_attempts >= 1:
                        raise ResearchContractError("invalid_model_output", "The model returned an invalid function-call response.", status="error") from exc
                    repair_attempts += 1
                    context.replay.append("ProtocolRepairRequested", message=str(exc)[:500])
                    continue
                self._assert_attempt_active(hooks, "after_model_result")
                context.mark_visual_source_shown(shown_ids)
                context.context_budget.record(step.usage)
                context.replay.append(
                    "ModelUsageRecorded",
                    input_tokens=step.usage.input_tokens,
                    output_tokens=step.usage.output_tokens,
                    total_input_tokens=context.context_budget.input_tokens,
                    total_output_tokens=context.context_budget.output_tokens,
                )
                self._commit_checkpoint(hooks, "model_result", context)
                if step.status == "failed":
                    failure = step.failure
                    raise ResearchContractError(
                        failure.code if failure else "model_unavailable",
                        failure.message if failure else "The model provider failed.",
                        status="error",
                        retryable=failure.retryable if failure else False,
                    )
                if step.status == "incomplete":
                    raise ResearchContractError("invalid_model_output", step.incomplete_reason or "The model response was incomplete.", status="error")
                calls = list(step.function_calls)
                if not calls:
                    if repair_attempts >= 1:
                        raise ResearchContractError("invalid_model_output", "A research response must contain function calls.", status="error")
                    repair_attempts += 1
                    context.replay.append("ProtocolRepairRequested", message="function calls required")
                    continue
                repair_attempts = 0

                terminal = [call for call in calls if call.name in {"submit_answer", "request_clarification"}]
                controls = [call for call in calls if call.name in {"manage_research_ledger", "record_visual_findings"}]
                unknown = [call for call in calls if call.name not in {"submit_answer", "request_clarification", "manage_research_ledger", "record_visual_findings", "search", "continue_result", "inspect", "read_text", "locate_page", "view_page", "view_asset"}]
                if unknown:
                    pending_outputs.extend(self._error_outputs(unknown, "unknown_tool", "The function is not in the active tool catalog."))
                    continue
                if terminal:
                    if len(terminal) != 1 or len(calls) != 1:
                        pending_outputs.extend(self._error_outputs(calls, "terminal_call_must_be_exclusive", "A terminal call must be the only call in a response."))
                        continue
                    call = terminal[0]
                    if call.name == "request_clarification":
                        if context.control.finalization_entered or context.control.terminal_submission_failed:
                            pending_outputs.append(
                                self._terminal_error_output(
                                    context,
                                    call,
                                    "invalid_terminal_submission",
                                    "Clarification cannot replace a rejected terminal submission.",
                                    hooks=hooks,
                                )
                            )
                            continue
                        try:
                            clarification = RequestClarificationArguments.model_validate(call.arguments)
                        except Exception as exc:
                            pending_outputs.append(self._error_output(call, "invalid_terminal_submission", str(exc)))
                            continue
                        self._assert_attempt_active(hooks, "clarification")
                        self._commit_checkpoint(hooks, "clarification", context)
                        return TurnResult(
                            outcome="clarification_required",
                            assistant_content=clarification.question,
                            stop_reason="clarification_required",
                            observed_revisions=context.refs.pinned_revisions,
                        )
                    try:
                        answer = SubmitAnswerArguments.model_validate(call.arguments)
                        self._assert_attempt_active(hooks, "finalization_result")
                        result = self._finalize_submission(context, answer)
                        self._commit_checkpoint(hooks, "completed", context)
                        return result
                    except ValidationError as exc:
                        pending_outputs.append(
                            self._terminal_error_output(
                                context,
                                call,
                                "invalid_terminal_submission",
                                "Terminal submission does not match the required schema.",
                                details=_safe_validation_details(exc, stage="terminal_schema"),
                                progress=progress,
                                hooks=hooks,
                            )
                        )
                        continue
                    except ResearchContractError as exc:
                        pending_outputs.append(
                            self._terminal_error_output(
                                context,
                                call,
                                exc.code,
                                exc.public_message,
                                details=_safe_contract_details(exc.code, exc.public_message, stage="terminal_validation"),
                                progress=progress,
                                hooks=hooks,
                            )
                        )
                        continue
                    except Exception:
                        pending_outputs.append(
                            self._terminal_error_output(
                                context,
                                call,
                                "invalid_terminal_submission",
                                "Terminal submission could not be validated.",
                                details=_safe_contract_details("invalid_terminal_submission", "Terminal submission could not be validated.", stage="terminal_validation"),
                                progress=progress,
                                hooks=hooks,
                            )
                        )
                        continue
                if controls and (len(controls) != 1 or len(calls) != 1):
                    pending_outputs.extend(self._error_outputs(calls, "control_call_must_be_exclusive", "A control call must be the only call in a response."))
                    continue
                if controls:
                    call = controls[0]
                    result = self._execute_function_call(tools, context, call, progress, hooks=hooks)
                    pending_outputs.append(ModelToolOutput(call_id=call.call_id, name=call.name, result=result))
                    continue

                available_handles = {item.handle_id for item in context.handles.items.values() if item.active}
                available_continuations = {item.continuation_id for item in context.continuations.active()} if context.continuations else set()
                for index, call in enumerate(calls):
                    if index >= 3:
                        result = self._error_result(call, "tool_call_limit", "Only three independent research calls may execute in one response.")
                    elif context.control.must_finalize:
                        result = self._error_result(
                            call,
                            "turn_must_finalize",
                            "The turn reached a finalization boundary before this call could execute.",
                        )
                    elif self._depends_on_sibling(call, available_handles, available_continuations, context):
                        result = self._error_result(call, "dependency_requires_next_decision", "This call depends on an ID created by a sibling call.")
                    else:
                        result = self._execute_function_call(tools, context, call, progress, hooks=hooks)
                        available_handles = {item.handle_id for item in context.handles.items.values() if item.active}
                        available_continuations = {item.continuation_id for item in context.continuations.active()} if context.continuations else set()
                    pending_outputs.append(ModelToolOutput(call_id=call.call_id, name=call.name, result=result))
                if not pending_outputs:
                    raise ResearchContractError("invalid_model_output", "No research call was accepted.", status="error")
        finally:
            context.attachments.clear()
            close = getattr(session, "close", None)
            if callable(close):
                close()

    @staticmethod
    def _submit_schema() -> dict[str, Any]:
        answer_block = {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": 12000},
                "evidence_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 64},
                "history_message_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "claim_type": {"type": "string", "enum": ["direct", "inference", "history_recall", "context_only"]},
            },
            "required": ["text", "evidence_ids", "history_message_ids", "claim_type"],
            "additionalProperties": False,
        }
        research_item_disposition = {
            "type": "object",
            "properties": {
                "research_item_id": {"type": "string", "minLength": 1, "maxLength": 120},
                "disposition": {"type": "string", "enum": ["supported", "conflicted", "insufficient", "blocked"]},
                "completion_basis": {"type": "string", "minLength": 1, "maxLength": 1000},
                "evidence_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 64},
                "missing": {"type": "string", "maxLength": 1000},
            },
            "required": ["research_item_id", "disposition", "completion_basis", "evidence_ids", "missing"],
            "additionalProperties": False,
        }
        return {"name": "submit_answer", "description": "Submit the validated research answer and finish the turn.", "parameters": {
            "type": "object", "properties": {
                "research_status": {"type": "string", "enum": ["complete", "partial", "insufficient"]},
                "answer_blocks": {"type": "array", "maxItems": 32, "items": answer_block},
                "research_item_dispositions": {"type": "array", "description": "One disposition for every user_constraint and research_item in the current Research Ledger.", "items": research_item_disposition},
                "limitations": {"type": "array", "items": {"type": "string"}},
                "missing_aspects": {"type": "array", "items": {"type": "string"}},
            }, "required": ["research_status", "answer_blocks", "research_item_dispositions", "limitations", "missing_aspects"], "additionalProperties": False,
        }}

    @staticmethod
    def _clarification_schema() -> dict[str, Any]:
        return {"name": "request_clarification", "description": "Ask the user for the missing scope detail and finish the turn.", "parameters": {
            "type": "object", "properties": {"question": {"type": "string", "minLength": 1, "maxLength": 1000}}, "required": ["question"], "additionalProperties": False,
        }}

    @staticmethod
    def _error_output(call: Any, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> ModelToolOutput:
        error: dict[str, Any] = {"code": code, "message": message, "retryable": False}
        if details:
            error["details"] = dict(details)
        result = ToolResult(call_id=call.call_id, tool_name=call.name, objective=str(call.arguments.get("objective", "research")), status="blocked", error=error).model_dump(mode="json")
        return ModelToolOutput(call_id=call.call_id, name=call.name, result=result)

    def _terminal_error_output(
        self,
        context: ResearchContext,
        call: Any,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        progress: ProgressCallback | None = None,
        hooks: Any | None = None,
    ) -> ModelToolOutput:
        attempt = self._record_terminal_failure(
            context,
            call_id=call.call_id,
            code=code,
            message=message,
            research_item_ids=self._terminal_item_ids(call),
        )
        self._commit_checkpoint(hooks, "terminal_rejected", context)
        if progress is not None:
            _emit(
                progress,
                "error",
                "终态提交被拒绝，需要修正后重新提交",
                error_code=code,
            )
        safe_details = dict(details or _safe_contract_details(code, message, stage="terminal_validation"))
        safe_details.update({"attempt": attempt, "max_attempts": 2})
        return self._error_output(
            call,
            code,
            message,
            details=safe_details,
        )

    @staticmethod
    def _terminal_item_ids(call: Any) -> list[str]:
        values = call.arguments.get("research_item_dispositions", [])
        if not isinstance(values, list):
            return []
        item_ids: list[str] = []
        for value in values:
            if not isinstance(value, Mapping):
                continue
            item_id = value.get("research_item_id", value.get("item_id"))
            if isinstance(item_id, str) and item_id not in item_ids:
                item_ids.append(item_id)
        return item_ids[:256]

    @staticmethod
    def _record_terminal_failure(
        context: ResearchContext,
        *,
        call_id: str,
        code: str,
        message: str,
        research_item_ids: list[str],
    ) -> int:
        attempt = context.control.reject_terminal_submission()
        safe_code = code if code in {
            "item_still_open",
            "ledger_item_coverage_mismatch",
            "completion_basis_required",
            "invalid_evidence_reference",
            "invalid_terminal_submission",
        } else "invalid_terminal_submission"
        if attempt > 2:
            context.replay.append(
                "TerminalSubmissionFailed",
                code="invalid_terminal_submission",
                call_id=call_id,
                research_item_ids=research_item_ids[:256],
                attempt=attempt,
            )
            record_agent_event(
                "agent.terminal_submission.failed",
                payload={"code": "invalid_terminal_submission", "call_id": call_id, "research_item_ids": research_item_ids[:256], "attempt": attempt},
            )
            raise ResearchContractError(
                "invalid_terminal_submission",
                "Terminal submission repair attempts are exhausted.",
                status="error",
                retryable=False,
            )
        context.replay.append(
            "TerminalSubmissionRejected",
            code=safe_code,
            call_id=call_id,
            research_item_ids=research_item_ids[:256],
            attempt=attempt,
        )
        record_agent_event(
            "agent.terminal_submission.rejected",
            payload={"code": safe_code, "call_id": call_id, "research_item_ids": research_item_ids[:256], "attempt": attempt},
        )
        return attempt

    @classmethod
    def _error_outputs(cls, calls: list[Any], code: str, message: str) -> list[ModelToolOutput]:
        return [cls._error_output(call, code, message) for call in calls]

    @staticmethod
    def _error_result(call: Any, code: str, message: str) -> dict[str, Any]:
        return ResearchTurnRunner._error_output(call, code, message).result

    @staticmethod
    def _depends_on_sibling(call: Any, available_handles: set[str], available_continuations: set[str], context: ResearchContext) -> bool:
        handles = call.arguments.get("handles")
        if isinstance(handles, list) and any(isinstance(value, str) and value not in available_handles and context.handles.has(value) for value in handles):
            return True
        continuation_id = call.arguments.get("continuation_id")
        return isinstance(continuation_id, str) and continuation_id not in available_continuations and any(item.continuation_id == continuation_id for item in context.continuations.active()) if context.continuations else False

    @staticmethod
    def _pending_images(context: ResearchContext) -> tuple[tuple[Mapping[str, str], ...], list[str]]:
        images: list[Mapping[str, str]] = []
        shown: list[str] = []
        for observation_id in tuple(context.pending_visual_sources):
            observation = context.observations.items.get(observation_id)
            if observation is None:
                continue
            for attachment_ref in observation.attachment_refs:
                attachment = context.attachments.items.get(attachment_ref)
                if attachment is not None:
                    images.append({"media_type": attachment.media_type, "data_base64": attachment.data_base64})
            shown.append(observation_id)
        return tuple(images), shown

    def _execute_function_call(
        self,
        tools: ResearchTools,
        context: ResearchContext,
        call: Any,
        progress: ProgressCallback,
        *,
        hooks: Any | None = None,
    ) -> dict[str, Any]:
        arguments = dict(call.arguments)
        arguments["call_id"] = call.call_id
        objective = _event_objective(arguments)
        locator = _public_locator(context, arguments=arguments)
        _emit(
            progress,
            "action",
            _tool_start_message(call.name, objective, locator),
            tool_name=call.name,
            objective=objective,
            locator=locator,
        )
        logical_key = tools.logical_operation_key(call.name, call.arguments)
        self._assert_attempt_active(hooks, "before_budget_reservation")
        if not context.budget.try_consume(call.name, logical_key):
            result = self._error_result(
                call,
                context.budget.stop_reason or "budget_exhausted",
                "The evidence research budget does not allow a new logical operation.",
            )
        else:
            self._commit_checkpoint(hooks, "budget_reserved", context)
            try:
                result = tools.execute(call.name, arguments)
            except ResearchContractError as exc:
                if exc.code == "stale_revision":
                    raise
                result = self._error_result(call, exc.code, exc.public_message)
            self._assert_attempt_active(hooks, "after_tool_result")
        research_item_ids = call.arguments.get("research_item_ids", [])
        context.record_tool_result(
            result,
            source_call_id=call.call_id,
            research_item_ids=research_item_ids if isinstance(research_item_ids, list) else (),
        )
        observation_ids = [
            item.get("observation_id")
            for item in result.get("observations", [])
            if isinstance(item, Mapping) and isinstance(item.get("observation_id"), str)
        ]
        if isinstance(research_item_ids, list):
            for observation_id in observation_ids:
                for research_item_id in research_item_ids:
                    if not isinstance(research_item_id, str):
                        continue
                    link = {"observation_id": observation_id, "research_item_id": research_item_id, "source_call_id": call.call_id}
                    if link not in context.evidence_links:
                        context.evidence_links.append(link)
                        context.replay.append("EvidenceLinked", **link)
        context.replay.append("ToolResult", call_id=call.call_id, tool_name=call.name, status=result.get("status"))
        self._commit_checkpoint(hooks, "tool_result", context)
        record_agent_event("agent.tool.result", payload={"call_id": call.call_id, "tool_name": call.name, "result": result})
        effect = result.get("effect") if isinstance(result.get("effect"), Mapping) else {}
        context.budget.record(str(result.get("status", "error")), effect)
        if context.budget.no_progress_streak >= 3:
            context.control.must_finalize = True
            context.control.stop_reason = "no_progress_limit"
        observation_count = int(effect.get("new_observations", 0) or 0)
        locator = _public_locator(context, arguments=arguments, result=result)
        error_code = str(result.get("error", {}).get("code")) if isinstance(result.get("error"), Mapping) else None
        _emit(
            progress,
            "evidence" if observation_count else "checkpoint",
            _tool_result_message(observation_count, effect, error_code),
            tool_name=call.name,
            objective=objective,
            locator=locator,
            effect={key: value for key, value in effect.items() if key == "kind" or (key.startswith("new_") and isinstance(value, int))},
            observation_count=observation_count,
            budget={"no_progress_streak": context.budget.no_progress_streak},
            error_code=error_code,
            retryable=bool(result.get("error", {}).get("retryable")) if isinstance(result.get("error"), Mapping) else None,
        )
        return {**result, "call_id": call.call_id, "tool_name": call.name}

    @staticmethod
    def _submission_from_legacy(answer: FinalAnswer) -> SubmitAnswerArguments:
        status = answer.research_status
        if status is None:
            status = "complete" if answer.status == "answered" else "insufficient"
        if (status in {"complete", "partial"} and answer.status != "answered") or (
            status == "insufficient" and answer.status != "insufficient_evidence"
        ):
            raise ResearchContractError(
                "invalid_terminal_submission",
                "The legacy answer outcome does not match its research status.",
                status="error",
            )
        return SubmitAnswerArguments(
            research_status=status,
            answer_blocks=answer.answer_blocks,
            research_item_dispositions=answer.research_item_dispositions,
            limitations=answer.limitations,
            missing_aspects=answer.missing_aspects,
        )

    @staticmethod
    def _finalize_submission(context: ResearchContext, answer: SubmitAnswerArguments) -> TurnResult:
        ledger = context.control.ledger
        if ledger is None or not ledger.items:
            raise ResearchContractError("ledger_required", "A non-empty Research Ledger is required before submission.", status="error")
        expected_ids = set(context.control.declared_item_ids) or {item.item_id for item in ledger.items}
        submitted = {item.research_item_id: item for item in answer.research_item_dispositions}
        if len(submitted) != len(answer.research_item_dispositions):
            raise ResearchContractError("ledger_item_coverage_mismatch", "Each ledger item must have exactly one disposition.", status="error")
        submitted_ids = set(submitted)
        if submitted_ids != expected_ids:
            missing = sorted(expected_ids - submitted_ids)
            unknown = sorted(submitted_ids - expected_ids)
            detail = f"missing={missing}" if missing else f"unknown={unknown}"
            raise ResearchContractError("ledger_item_coverage_mismatch", f"Ledger disposition coverage mismatch ({detail}).", status="error")

        item_by_id = {item.item_id: item for item in ledger.items}
        has_document_claim = any(
            block.claim_type in {"direct", "inference"}
            for block in answer.answer_blocks
        )
        for item_id in sorted(expected_ids):
            ledger_item = item_by_id.get(item_id)
            disposition = submitted[item_id]
            if ledger_item is None:
                raise ResearchContractError("ledger_item_coverage_mismatch", "The submitted ledger item is unknown.", status="error")
            if ledger_item.lifecycle != "terminal":
                raise ResearchContractError("item_still_open", "Every Research Ledger item must be terminal before submission.", status="error")
            if not disposition.completion_basis.strip():
                raise ResearchContractError("completion_basis_required", "Every disposition requires a completion_basis.", status="error")
            if ledger_item.disposition and ledger_item.disposition != disposition.disposition:
                raise ResearchContractError("invalid_item_disposition", "The submitted disposition does not match the ledger state.", status="error")
            if disposition.disposition in {"insufficient", "blocked"} and not disposition.missing.strip():
                raise ResearchContractError("invalid_item_disposition", "Restricted dispositions require missing information.", status="error")
            if ledger_item.kind == "research_item" and disposition.disposition in {"supported", "conflicted"} and not disposition.evidence_ids and has_document_claim:
                raise ResearchContractError("invalid_evidence_reference", "Research item conclusions require current-turn evidence.", status="error")
            if disposition.disposition in {"insufficient", "blocked"} and not (
                context.control.stop_reason
                or context.budget.requires_finalization
            ):
                raise ResearchContractError(
                    "invalid_item_disposition",
                    "Restricted closure requires an explicit research boundary; continue researching instead of submitting yet.",
                    status="error",
                )
            for evidence_id in disposition.evidence_ids:
                observation = context.observations.items.get(evidence_id)
                if observation is None or observation.source_kind not in {"markdown_lines", "pdf_page", "visual_finding"}:
                    raise ResearchContractError("invalid_evidence_reference", "Only current-turn text or visual findings can support a disposition.", status="error")
                try:
                    context.refs.accept(observation.source_ref)
                except ResearchContractError as exc:
                    raise ResearchContractError(exc.code, exc.public_message, status="error") from exc

        citations: list[CitationSnapshot] = []
        rendered: list[str] = []
        registry = CitationRegistry(context.observations)
        seen: set[str] = set()
        for block in answer.answer_blocks:
            if block.claim_type == "history_recall":
                if any(message_id not in context.history_message_ids for message_id in block.history_message_ids):
                    raise ResearchContractError("invalid_terminal_submission", "The answer cited a history message outside this turn.", status="error")
                rendered.append(block.text.strip())
                continue
            if block.claim_type == "context_only":
                if any(
                    marker in block.text.casefold()
                    for marker in (
                        "document", "paper", "pdf", "page", "line", "figure", "table", "asset",
                        "论文", "文档", "页面", "图", "表", "行",
                    )
                ):
                    raise ResearchContractError(
                        "context_only_document_claim",
                        "Context-only claims cannot assert document facts.",
                        status="error",
                    )
                rendered.append(block.text.strip())
                continue
            for evidence_id in block.evidence_ids:
                observation = context.observations.items.get(evidence_id)
                if observation is None or observation.source_kind not in {"markdown_lines", "pdf_page", "visual_finding"}:
                    raise ResearchContractError("invalid_evidence_reference", "Only text or visual findings can support a document claim.", status="error")
                try:
                    context.refs.accept(observation.source_ref)
                except ResearchContractError as exc:
                    raise ResearchContractError(exc.code, exc.public_message, status="error") from exc
            text, evidence_ids = normalize_answer_evidence(block.text, block.evidence_ids, context.observations)
            block_citations = registry.citations_for(evidence_ids)
            for citation in block_citations:
                if citation.citation_id not in seen:
                    seen.add(citation.citation_id)
                    citations.append(citation)
            rendered.append(f"{text} {' '.join(f'[{item.citation_id}]' for item in block_citations)}".strip())

        derived_status = derive_research_status([submitted[item_id] for item_id in sorted(expected_ids)])
        if answer.research_status != derived_status:
            raise ResearchContractError("invalid_terminal_submission", "research_status must match the derived ledger status.", status="error")
        if derived_status in {"complete", "partial"} and not rendered:
            raise ResearchContractError("invalid_terminal_submission", "An answered result requires an answer block.", status="error")
        if derived_status == "partial" and not answer.missing_aspects:
            raise ResearchContractError("invalid_terminal_submission", "Partial answers require missing aspects.", status="error")
        stop_reason = context.control.stop_reason or context.budget.stop_reason or ("insufficient_evidence" if derived_status == "insufficient" else "research_complete")
        if derived_status == "insufficient":
            context.replay.append(
                "ResearchLedgerFinalized",
                status=derived_status,
                item_ids=sorted(expected_ids),
            )
            content = "Evidence was not sufficient to answer this question."
            details = [*answer.limitations, *answer.missing_aspects]
            if details:
                content += "\n\n" + " ".join(details)
            return TurnResult(outcome="insufficient_evidence", research_status="insufficient", assistant_content=content, limitations=answer.limitations, stop_reason=stop_reason, observed_revisions=context.refs.pinned_revisions)
        context.replay.append(
            "ResearchLedgerFinalized",
            status=derived_status,
            item_ids=sorted(expected_ids),
        )
        return TurnResult(outcome="answered", research_status=derived_status, assistant_content="\n\n".join(rendered), citations=citations, limitations=answer.limitations, stop_reason=stop_reason, observed_revisions=context.refs.pinned_revisions)

    @classmethod
    def _context_limit_result(cls, context: ResearchContext) -> TurnResult:
        context.control.enter_finalization("context_limit")
        raise ResearchContractError(
            "context_limit",
            "The active research turn reached its model context limit before finalization.",
            status="error",
            retryable=False,
        )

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

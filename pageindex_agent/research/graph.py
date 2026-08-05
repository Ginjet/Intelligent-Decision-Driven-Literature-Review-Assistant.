"""One synchronous LangGraph for a single autonomous evidence-bounded turn."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

from ..domain import CitationSnapshot, TurnRequest, TurnResult
from ..model_contracts import ModelStepInput, ModelToolOutput
from ..ports import ModelTurnSession, PageIndexResearchView, ProgressCallback, ProgressEvent
from ..trace import record_agent_event
from .contracts import Clarification, Decision, FinalAnswer, RequestClarificationArguments, SubmitAnswerArguments, ToolResult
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
        if callable(getattr(session, "next_step", None)):
            return self._run_function_loop(request, progress, session)
        return self._run_legacy(request, progress, session)

    def _run_legacy(self, request: TurnRequest, progress: ProgressCallback | None, session: ModelTurnSession) -> TurnResult:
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

    def _run_function_loop(
        self,
        request: TurnRequest,
        progress: ProgressCallback | None,
        session: ModelTurnSession,
    ) -> TurnResult:
        """Run the formal native-function protocol for one frozen turn."""

        progress = progress or (lambda _event: None)
        context = ResearchContext.create(request)
        # The formal loop is bounded by token/no-progress and local resource
        # contracts, not by an arbitrary number of successful tool calls.
        context.budget.max_tool_calls = 1_000_000
        context.budget.max_vision_calls = 1_000_000
        context.budget.max_no_progress = 3
        tools = ResearchTools(self.view, context, vision=bool(getattr(session, "vision", False)), formal=True)
        context.vision_enabled = tools.vision
        terminal_tools = [self._submit_schema(), self._clarification_schema()]
        catalog = [*tools.schemas(), *terminal_tools]
        configure = getattr(session, "configure_turn", None)
        if callable(configure):
            configure(request, context.model_context(), tools=catalog)
        set_retry_callback = getattr(session, "set_retry_callback", None)
        if callable(set_retry_callback):
            set_retry_callback(lambda attempt, total: _emit(progress, "action", f"模型调用失败，正在重试（第 {attempt}/{total} 次）"))

        pending_outputs: list[ModelToolOutput] = []
        replay_offset = 0
        repair_attempts = 0
        try:
            while True:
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
                    context.control.must_finalize = True
                _emit(progress, "phase", "正在收敛研究结果" if must_finalize else "正在判断下一项研究动作")
                state_events = context.replay.since(replay_offset)
                replay_offset = len(context.replay.events)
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
                context.mark_visual_source_shown(shown_ids)
                context.context_budget.record(step.usage)
                context.replay.append(
                    "ModelUsageRecorded",
                    input_tokens=step.usage.input_tokens,
                    output_tokens=step.usage.output_tokens,
                    total_input_tokens=context.context_budget.input_tokens,
                    total_output_tokens=context.context_budget.output_tokens,
                )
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
                controls = [call for call in calls if call.name in {"manage_research_checklist", "record_visual_findings"}]
                unknown = [call for call in calls if call.name not in {"submit_answer", "request_clarification", "manage_research_checklist", "record_visual_findings", "search", "continue_result", "inspect", "read_text", "locate_page", "view_page", "view_asset"}]
                if unknown:
                    pending_outputs.extend(self._error_outputs(unknown, "unknown_tool", "The function is not in the active tool catalog."))
                    continue
                if terminal:
                    if len(terminal) != 1 or len(calls) != 1:
                        pending_outputs.extend(self._error_outputs(calls, "terminal_call_must_be_exclusive", "A terminal call must be the only call in a response."))
                        continue
                    call = terminal[0]
                    if call.name == "request_clarification":
                        try:
                            clarification = RequestClarificationArguments.model_validate(call.arguments)
                        except Exception as exc:
                            pending_outputs.append(self._error_output(call, "invalid_terminal_submission", str(exc)))
                            continue
                        return TurnResult(
                            outcome="clarification_required",
                            assistant_content=clarification.question,
                            stop_reason="clarification_required",
                            observed_revisions=context.refs.pinned_revisions,
                        )
                    try:
                        answer = SubmitAnswerArguments.model_validate(call.arguments)
                        return self._finalize_submission(context, answer)
                    except ResearchContractError as exc:
                        pending_outputs.append(self._error_output(call, exc.code, exc.public_message))
                        continue
                    except Exception as exc:
                        pending_outputs.append(self._error_output(call, "invalid_terminal_submission", str(exc)))
                        continue
                if controls and (len(controls) != 1 or len(calls) != 1):
                    pending_outputs.extend(self._error_outputs(calls, "control_call_must_be_exclusive", "A control call must be the only call in a response."))
                    continue
                if controls:
                    call = controls[0]
                    result = self._execute_function_call(tools, context, call, progress)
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
                        result = self._execute_function_call(tools, context, call, progress)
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
                "evidence_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "history_message_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "claim_type": {"type": "string", "enum": ["direct", "inference", "history_recall"]},
            },
            "required": ["text", "evidence_ids", "history_message_ids", "claim_type"],
            "additionalProperties": False,
        }
        research_item_disposition = {
            "type": "object",
            "properties": {
                "research_item_id": {"type": "string", "minLength": 1, "maxLength": 120},
                "disposition": {"type": "string", "enum": ["supported", "conflicted", "insufficient"]},
                "evidence_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "missing": {"type": "string", "maxLength": 1000},
            },
            "required": ["research_item_id", "disposition", "evidence_ids", "missing"],
            "additionalProperties": False,
        }
        return {"name": "submit_answer", "description": "Submit the validated research answer and finish the turn.", "parameters": {
            "type": "object", "properties": {
                "research_status": {"type": "string", "enum": ["complete", "partial", "insufficient"]},
                "answer_blocks": {"type": "array", "maxItems": 32, "items": answer_block},
                "research_item_dispositions": {"type": "array", "maxItems": 8, "items": research_item_disposition},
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
    def _error_output(call: Any, code: str, message: str) -> ModelToolOutput:
        result = ToolResult(call_id=call.call_id, tool_name=call.name, objective=str(call.arguments.get("objective", "research")), status="blocked", error={"code": code, "message": message, "retryable": False}).model_dump(mode="json")
        return ModelToolOutput(call_id=call.call_id, name=call.name, result=result)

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

    def _execute_function_call(self, tools: ResearchTools, context: ResearchContext, call: Any, progress: ProgressCallback) -> dict[str, Any]:
        arguments = dict(call.arguments)
        arguments["call_id"] = call.call_id
        try:
            result = tools.execute(call.name, arguments)
        except ResearchContractError as exc:
            if exc.code == "stale_revision":
                raise
            result = self._error_result(call, exc.code, exc.public_message)
        context.record_tool_result(result)
        research_item_ids = call.arguments.get("research_item_ids", [])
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
        record_agent_event("agent.tool.result", payload={"call_id": call.call_id, "tool_name": call.name, "result": result})
        effect = result.get("effect") if isinstance(result.get("effect"), Mapping) else {}
        context.budget.tool_calls += 1
        context.budget.record(str(result.get("status", "error")), effect)
        if context.budget.no_progress_streak >= 3:
            context.control.must_finalize = True
            context.control.stop_reason = "no_progress_limit"
        observation_count = int(effect.get("new_observations", 0) or 0)
        _emit(progress, "evidence" if observation_count else "checkpoint", "已获得新的研究状态" if effect else "研究动作已处理", tool_name=call.name, observation_count=observation_count, budget={"no_progress_streak": context.budget.no_progress_streak}, error_code=str(result.get("error", {}).get("code")) if isinstance(result.get("error"), Mapping) else None)
        return {**result, "call_id": call.call_id, "tool_name": call.name}

    @staticmethod
    def _finalize_submission(context: ResearchContext, answer: SubmitAnswerArguments) -> TurnResult:
        if context.control.checklist is not None:
            dispositions = {item.research_item_id: item for item in answer.research_item_dispositions}
            required = {item.research_item_id for item in context.control.checklist.items if item.priority == "required"}
            if not required.issubset(dispositions):
                raise ResearchContractError("invalid_terminal_submission", "Every required checklist item needs a disposition.", status="error")
            if answer.research_status == "complete" and any(dispositions[item].disposition == "insufficient" for item in required):
                raise ResearchContractError("invalid_terminal_submission", "A complete answer cannot leave a required checklist item insufficient.", status="error")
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
            for evidence_id in block.evidence_ids:
                observation = context.observations.items.get(evidence_id)
                if observation is None or observation.source_kind not in {"markdown_lines", "pdf_page", "visual_finding"}:
                    raise ResearchContractError("invalid_evidence_reference", "Only text or visual findings can support a document claim.", status="error")
            text, evidence_ids = normalize_answer_evidence(block.text, block.evidence_ids, context.observations)
            if block.claim_type == "inference" and not any(word in text.casefold() for word in ("may", "might", "likely", "suggest", "可能", "推断", "推测")):
                raise ResearchContractError("invalid_terminal_submission", "Inference claims must use inference wording.", status="error")
            block_citations = registry.citations_for(evidence_ids)
            for citation in block_citations:
                if citation.citation_id not in seen:
                    seen.add(citation.citation_id)
                    citations.append(citation)
            rendered.append(f"{text} {' '.join(f'[{item.citation_id}]' for item in block_citations)}".strip())
        if answer.research_status in {"complete", "partial"} and not rendered:
            raise ResearchContractError("invalid_terminal_submission", "An answered result requires an answer block.", status="error")
        if answer.research_status == "partial" and not answer.missing_aspects:
            raise ResearchContractError("invalid_terminal_submission", "Partial answers require missing aspects.", status="error")
        if answer.research_status == "insufficient":
            content = "Evidence was not sufficient to answer this question."
            details = [*answer.limitations, *answer.missing_aspects]
            if details:
                content += "\n\n" + " ".join(details)
            return TurnResult(outcome="insufficient_evidence", research_status="insufficient", assistant_content=content, limitations=answer.limitations, stop_reason=context.control.stop_reason or "insufficient_evidence", observed_revisions=context.refs.pinned_revisions)
        return TurnResult(outcome="answered", research_status=answer.research_status, assistant_content="\n\n".join(rendered), citations=citations, limitations=answer.limitations, stop_reason=context.control.stop_reason or "research_complete", observed_revisions=context.refs.pinned_revisions)

    @staticmethod
    def _context_limit_result(context: ResearchContext) -> TurnResult:
        return TurnResult(
            outcome="insufficient_evidence",
            research_status="insufficient",
            assistant_content="Evidence was not sufficient to answer this question.",
            limitations=["context_limit"],
            stop_reason="context_limit",
            observed_revisions=context.refs.pinned_revisions,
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

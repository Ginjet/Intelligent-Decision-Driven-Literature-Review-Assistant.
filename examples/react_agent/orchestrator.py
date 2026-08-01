"""Fixed bootstrap and ordered serial ReAct tool orchestration."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .citations import validate_answer
from .config import RuntimeSettings
from .contracts import FinalAnswer, QueryPlan, ToolObservation
from .model_client import ModelTurn
from .prompts import REACT_PROMPT
from .state import AgentRunState, progress_snapshot


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    """Successful terminal value for one independent question."""

    state: AgentRunState
    answer: FinalAnswer
    trace_path: Path | None
    stop_reason: str


class AgentRunError(RuntimeError):
    """A failed run whose diagnostic trace has already been finalized."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        state: AgentRunState,
        trace_path: Path | None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.state = state
        self.trace_path = trace_path
        self.details = dict(details) if details is not None else {}
        super().__init__(message)


def _json_value(value: object) -> object:
    """Return a deterministic, non-secret value suitable for fingerprints."""

    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if key.lower() in {
                "api_key",
                "authorization",
                "data_base64",
                "image_base64",
            }:
                result[key] = "<redacted>"
            else:
                result[key] = _json_value(item)
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _json_value(model_dump())
    return repr(value)


def _exception_detail(exc: BaseException) -> dict[str, str]:
    """Keep the native exception identity while avoiding provider payloads."""

    return {
        "type": type(exc).__name__,
        "message": str(exc) or type(exc).__name__,
    }


class AgentOrchestrator:
    """Run Query Planning, fixed retrieval, and a bounded ReAct loop."""

    def __init__(
        self,
        model: object,
        tools: object,
        trace: object,
        runtime: RuntimeSettings,
    ) -> None:
        self.model = model
        self.tools = tools
        self.trace = trace
        self.runtime = runtime
        self._last_result: AgentRunResult | None = None
        self._last_error: AgentRunError | None = None

    @staticmethod
    def _new_run_id() -> str:
        return f"run_{uuid4().hex}"

    def run_question(self, question: str) -> AgentRunResult:
        """Run one question without carrying state from any earlier question."""

        normalized_question = question.strip()
        if not normalized_question:
            raise ValueError("question must be non-empty")

        state = AgentRunState(
            run_id=self._new_run_id(),
            original_question=normalized_question,
        )
        seen_fingerprints: set[str] = set()
        self.trace.start_run(state.run_id)

        try:
            state.query_plan = self._plan_question(state, normalized_question)
            self._trace_query_plan(state.query_plan)
            bootstrap = self.tools.search_documents(
                state,
                query=state.query_plan.standalone_query,
                purpose="primary",
                mode="auto",
                decision_summary="fixed bootstrap search",
                step=0,
            )
            replay = self._initial_replay(
                normalized_question,
                state.query_plan,
                bootstrap,
            )
            result = self._run_react(state, replay, seen_fingerprints)
        except AgentRunError as exc:
            self._last_result = None
            self._last_error = exc
            raise
        except Exception as exc:
            self._fail_run(
                state,
                code="agent_run_error",
                message=str(exc) or type(exc).__name__,
                details={"original_error": _exception_detail(exc)},
                cause=exc,
            )

        self._last_result = result
        self._last_error = None
        return result

    def _plan_question(self, state: AgentRunState, question: str) -> QueryPlan:
        started = time.perf_counter()
        try:
            plan = QueryPlan.model_validate(self.model.plan_question(question))
        except (TypeError, ValueError) as exc:
            original_error = _exception_detail(exc)
            self._trace_model_error(
                "query_plan",
                original_error,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                retrying=True,
            )
            repair = getattr(self.model, "repair_plan", None)
            if not callable(repair):
                self._fail_run(
                    state,
                    code="model_schema_error",
                    message=f"Query plan validation failed: {exc}",
                    details={"original_error": original_error},
                    cause=exc,
                )
            try:
                plan = QueryPlan.model_validate(repair(question, str(exc)))
            except (TypeError, ValueError) as repaired_exc:
                repair_error = _exception_detail(repaired_exc)
                self._trace_model_error(
                    "query_plan",
                    original_error,
                    elapsed_ms=(time.perf_counter() - started) * 1000,
                    repair_error=repair_error,
                )
                self._fail_run(
                    state,
                    code="model_schema_error",
                    message=f"Query plan repair failed: {repaired_exc}",
                    details={
                        "original_error": original_error,
                        "repair_error": repair_error,
                    },
                    cause=repaired_exc,
                )
        self._trace_model(
            "query_plan",
            (time.perf_counter() - started) * 1000,
            plan,
        )
        return plan

    def _initial_replay(
        self,
        question: str,
        plan: QueryPlan,
        bootstrap: ToolObservation,
    ) -> list[dict[str, object]]:
        initial_replay = getattr(self.model, "initial_replay", None)
        if callable(initial_replay):
            replay = initial_replay(question, plan, bootstrap)
            if not isinstance(replay, list):
                raise TypeError("model.initial_replay() must return a list")
            return replay

        context = {
            "original_question": question,
            "query_plan": plan.model_dump(),
            "bootstrap_observation": bootstrap.payload,
        }
        return [
            {"role": "developer", "content": REACT_PROMPT},
            {
                "role": "user",
                "content": json.dumps(context, ensure_ascii=False, separators=(",", ":")),
            },
        ]

    def _run_react(
        self,
        state: AgentRunState,
        replay: list[dict[str, object]],
        seen_fingerprints: set[str],
    ) -> AgentRunResult:
        specs = self.tools.specs()
        while True:
            remaining_actions = self.runtime.max_agent_actions - state.agent_action_count
            turn = self._next_turn(state, replay, specs, remaining_actions)
            self._append_output_items(replay, turn)

            if turn.final_answer is not None:
                answer = self._validated_answer(state, replay, turn.final_answer)
                return self._complete_run(
                    state,
                    answer,
                    stop_reason=answer.status,
                )

            tool_results: list[dict[str, object]] = []
            for call in turn.tool_calls:
                state.agent_action_count += 1
                step = state.agent_action_count
                before = progress_snapshot(state)
                fingerprint = self._action_fingerprint(call.name, call.arguments)
                repeated_action = fingerprint in seen_fingerprints
                seen_fingerprints.add(fingerprint)

                tool_started = time.perf_counter()
                try:
                    observation = self.tools.execute(
                        call.name,
                        dict(call.arguments),
                        state,
                        step=step,
                    )
                except (TypeError, ValueError) as exc:
                    observation = ToolObservation(
                        payload={
                            "tool_error": {
                                "code": "tool_contract_error",
                                "message": str(exc),
                                "retryable": False,
                            }
                        },
                        made_progress=False,
                    )
                    reason = call.arguments.get("decision_summary")
                    if not isinstance(reason, str) or not reason.strip():
                        reason = "invalid tool call"
                    trace_start = getattr(self.trace, "tool_started", None)
                    trace_failed = getattr(self.trace, "tool_failed", None)
                    if callable(trace_start):
                        trace_start(step, call.name, dict(call.arguments), reason)
                    if callable(trace_failed):
                        trace_failed(
                            step,
                            call.name,
                            (time.perf_counter() - tool_started) * 1000,
                            dict(observation.payload["tool_error"]),
                        )

                after = progress_snapshot(state)
                made_progress = (
                    observation.made_progress
                    and before != after
                    and not repeated_action
                )
                if made_progress:
                    state.no_progress_count = 0
                else:
                    state.no_progress_count += 1
                tool_results.append(
                    {
                        "call_id": call.call_id,
                        "payload": observation.payload,
                        "images": [
                            {
                                "media_type": image.media_type,
                                "data_base64": image.data_base64,
                                "observation_id": image.observation_id,
                            }
                            for image in observation.images
                        ],
                    }
                )

            self._append_tool_results(replay, tool_results)

            if state.agent_action_count >= self.runtime.max_agent_actions:
                return self._forced_finalize(state, replay, "action_limit")
            if state.no_progress_count >= self.runtime.max_no_progress_actions:
                return self._forced_finalize(state, replay, "no_progress_limit")

    def _next_turn(
        self,
        state: AgentRunState,
        replay: list[dict[str, object]],
        specs: list[dict[str, object]],
        remaining_actions: int,
    ) -> ModelTurn:
        started = time.perf_counter()
        try:
            turn = self.model.decide(replay, specs)
            self._validate_turn(turn, remaining_actions)
            self._trace_model(
                "react",
                (time.perf_counter() - started) * 1000,
                turn,
            )
            return turn
        except (TypeError, ValueError) as exc:
            original_error = _exception_detail(exc)
            self._trace_model_error(
                "react",
                original_error,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                retrying=True,
            )
            repair = getattr(self.model, "repair_turn", None)
            if not callable(repair):
                self._fail_run(
                    state,
                    code="model_schema_error",
                    message=f"Model turn validation failed: {exc}",
                    details={"original_error": original_error},
                    cause=exc,
                )
            try:
                repaired = repair(str(exc), replay, specs)
                self._validate_turn(repaired, remaining_actions)
                self._trace_model(
                    "react_repair",
                    (time.perf_counter() - started) * 1000,
                    repaired,
                )
                return repaired
            except (TypeError, ValueError) as repaired_exc:
                repair_error = _exception_detail(repaired_exc)
                self._trace_model_error(
                    "react",
                    original_error,
                    elapsed_ms=(time.perf_counter() - started) * 1000,
                    repair_error=repair_error,
                )
                self._fail_run(
                    state,
                    code="model_schema_error",
                    message=f"Model turn repair failed: {repaired_exc}",
                    details={
                        "original_error": original_error,
                        "repair_error": repair_error,
                    },
                    cause=repaired_exc,
                )

    @staticmethod
    def _validate_turn(turn: object, remaining_actions: int) -> None:
        tool_calls = getattr(turn, "tool_calls", None)
        final_answer = getattr(turn, "final_answer", None)
        if not isinstance(tool_calls, tuple):
            raise TypeError("ModelTurn.tool_calls must be a tuple")
        if len(tool_calls) >= 1 and final_answer is None:
            call_ids: list[str] = []
            for call in tool_calls:
                call_id = getattr(call, "call_id", None)
                if not isinstance(call_id, str) or not call_id.strip():
                    raise ValueError("Every tool call must have a non-empty call ID")
                call_ids.append(call_id)
            if len(set(call_ids)) != len(call_ids):
                raise ValueError("Tool call IDs must be unique within a turn")
            if len(tool_calls) > remaining_actions:
                raise ValueError(
                    "Tool call count exceeds remaining action budget "
                    f"({remaining_actions})"
                )
            return
        if len(tool_calls) == 0 and final_answer is not None:
            return
        if len(tool_calls) > 0:
            raise ValueError("A turn cannot contain both a tool call and an answer")
        raise ValueError("A turn must contain one or more tool calls or one final answer")

    def _append_output_items(
        self,
        replay: list[dict[str, object]],
        turn: ModelTurn,
    ) -> None:
        # The model adapter owns replay-item normalization; the fallback is
        # useful for deterministic scripted models that only expose ModelTurn.
        append = getattr(self.model, "append_model_output", None)
        if callable(append):
            append(replay, turn.output_items)
            return
        for item in turn.output_items:
            replay.append(dict(item))

    def _append_tool_results(
        self,
        replay: list[dict[str, object]],
        results: list[dict[str, object]],
    ) -> None:
        append_group = getattr(self.model, "append_tool_results", None)
        if callable(append_group):
            append_group(replay, results)
            return

        append = getattr(self.model, "append_tool_result", None)
        if callable(append) and len(results) == 1:
            result = results[0]
            append(
                replay,
                call_id=result["call_id"],
                payload=result["payload"],
                images=result["images"],
            )
            return

        # Keep compatibility with minimal scripted clients while preserving
        # the Chat Completions ordering rule for multi-call turns.
        for result in results:
            replay.append(
                {
                    "type": "function_call_output",
                    "call_id": result["call_id"],
                    "output": json.dumps(
                        result["payload"],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                }
            )
        for result in results:
            for image in result["images"]:
                replay.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "Visual observation "
                                    f"{image['observation_id']}."
                                ),
                            },
                            {
                                "type": "input_image",
                                "image_url": (
                                    f"data:{image['media_type']};base64,"
                                    f"{image['data_base64']}"
                                ),
                            },
                        ],
                    }
                )

    def _validated_answer(
        self,
        state: AgentRunState,
        replay: list[dict[str, object]],
        answer: FinalAnswer,
    ) -> FinalAnswer:
        candidate = FinalAnswer.model_validate(answer)
        try:
            self._accept_answer_observations(state, candidate)
            validate_answer(candidate, state.citations)
            return candidate
        except ValueError as exc:
            original_error = _exception_detail(exc)
            self._trace_model_error(
                "final_answer",
                original_error,
                retrying=True,
            )
            repair = getattr(self.model, "repair_answer", None)
            if not callable(repair):
                self._fail_run(
                    state,
                    code="citation_validation_error",
                    message=f"Answer validation failed: {exc}",
                    details={"original_error": original_error},
                    cause=exc,
                )
            try:
                repaired_turn = repair(
                    str(exc),
                    replay,
                    self._allowed_observations(state),
                )
                self._validate_final_turn(repaired_turn)
                self._append_output_items(replay, repaired_turn)
                repaired = FinalAnswer.model_validate(repaired_turn.final_answer)
                self._accept_answer_observations(state, repaired)
                validate_answer(repaired, state.citations)
                return repaired
            except (TypeError, ValueError) as repaired_exc:
                repair_error = _exception_detail(repaired_exc)
                self._trace_model_error(
                    "final_answer",
                    original_error,
                    repair_error=repair_error,
                )
                self._fail_run(
                    state,
                    code="citation_validation_error",
                    message=f"Answer repair failed: {repaired_exc}",
                    details={
                        "original_error": original_error,
                        "repair_error": repair_error,
                    },
                    cause=repaired_exc,
                )

    def _forced_finalize(
        self,
        state: AgentRunState,
        replay: list[dict[str, object]],
        stop_reason: str,
    ) -> AgentRunResult:
        finalize = getattr(self.model, "forced_finalize", None)
        if not callable(finalize):
            self._fail_run(
                state,
                code="model_schema_error",
                message="Model client does not support forced finalization",
            )
        try:
            turn = finalize(replay)
            self._validate_final_turn(turn)
            self._append_output_items(replay, turn)
            answer = FinalAnswer.model_validate(turn.final_answer)
            self._accept_answer_observations(state, answer)
            validate_answer(answer, state.citations)
        except (TypeError, ValueError) as exc:
            self._fail_run(
                state,
                code="model_schema_error",
                message=f"Forced finalization failed: {exc}",
                details={"original_error": _exception_detail(exc)},
                cause=exc,
            )
        return self._complete_run(state, answer, stop_reason=stop_reason)

    @staticmethod
    def _validate_final_turn(turn: object) -> None:
        tool_calls = getattr(turn, "tool_calls", None)
        final_answer = getattr(turn, "final_answer", None)
        if tool_calls != () or final_answer is None:
            raise ValueError("Finalization must return one answer and no tool calls")

    @staticmethod
    def _accept_answer_observations(
        state: AgentRunState,
        answer: FinalAnswer,
    ) -> None:
        selected: list[tuple[str, list[Mapping[str, object]]]] = []
        for block in answer.answer_blocks:
            for observation_id in block.evidence_ids:
                observation = state.observations.require(observation_id)
                sources = observation.get("citation_sources")
                if not isinstance(sources, list) or not sources:
                    raise ValueError(
                        f"Observation {observation_id} does not contain a citable source"
                    )
                if any(not isinstance(source, Mapping) for source in sources):
                    raise ValueError(
                        f"Observation {observation_id} contains an invalid citable source"
                    )
                selected.append((observation_id, list(sources)))
        for observation_id, sources in selected:
            state.citations.accept_observation(observation_id, sources)

    @staticmethod
    def _allowed_observations(state: AgentRunState) -> list[dict[str, object]]:
        allowed: list[dict[str, object]] = []
        for observation in state.observations.as_list():
            allowed.append(
                {
                    key: observation[key]
                    for key in ("observation_id", "kind", "node_ref", "locator", "source_kind")
                    if key in observation
                }
            )
        return allowed

    @staticmethod
    def _action_fingerprint(name: str, arguments: Mapping[str, object]) -> str:
        normalized = {
            key: _json_value(value)
            for key, value in arguments.items()
            if key != "decision_summary"
        }
        return f"{name}:" + json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def _trace_query_plan(self, plan: QueryPlan) -> None:
        method = getattr(self.trace, "query_plan_completed", None)
        if callable(method):
            method(plan.model_dump())

    def _trace_model(
        self,
        phase: str,
        elapsed_ms: float,
        turn_or_plan: object,
    ) -> None:
        method = getattr(self.trace, "model_completed", None)
        if not callable(method):
            return
        summary: dict[str, object]
        if isinstance(turn_or_plan, QueryPlan):
            summary = {"kind": "query_plan"}
        else:
            summary = {
                "tool_calls": len(getattr(turn_or_plan, "tool_calls", ())),
                "has_final_answer": getattr(turn_or_plan, "final_answer", None)
                is not None,
                "input_tokens": getattr(turn_or_plan, "input_tokens", None),
                "output_tokens": getattr(turn_or_plan, "output_tokens", None),
            }
        method(phase, elapsed_ms, summary)

    def _trace_model_error(
        self,
        phase: str,
        error: Mapping[str, object],
        *,
        elapsed_ms: float | None = None,
        retrying: bool = False,
        repair_error: Mapping[str, object] | None = None,
    ) -> None:
        method = getattr(self.trace, "model_error", None)
        if callable(method):
            method(
                phase,
                dict(error),
                elapsed_ms=elapsed_ms,
                retrying=retrying,
                repair_error=(dict(repair_error) if repair_error is not None else None),
            )

    def _complete_run(
        self,
        state: AgentRunState,
        answer: FinalAnswer,
        *,
        stop_reason: str,
    ) -> AgentRunResult:
        payload = {
            "status": "completed",
            "stop_reason": stop_reason,
            "agent_action_count": state.agent_action_count,
            "no_progress_count": state.no_progress_count,
            "query_plan": (
                state.query_plan.model_dump() if state.query_plan is not None else None
            ),
            "observations": state.observations.as_list(),
            "accepted_evidence": state.citations.accepted_evidence(),
            "citations": state.citations.as_list(),
            "answer": answer.model_dump(),
        }
        trace_path = self.trace.finish(payload)
        return AgentRunResult(
            state=state,
            answer=answer,
            trace_path=trace_path,
            stop_reason=stop_reason,
        )

    def _fail_run(
        self,
        state: AgentRunState,
        *,
        code: str,
        message: str,
        details: Mapping[str, object] | None = None,
        cause: BaseException | None = None,
    ) -> Any:
        error_payload: dict[str, object] = {"code": code, "message": message}
        if details:
            error_payload["details"] = dict(details)
        payload = {
            "status": "failed",
            "stop_reason": code,
            "agent_action_count": state.agent_action_count,
            "no_progress_count": state.no_progress_count,
            "query_plan": (
                state.query_plan.model_dump() if state.query_plan is not None else None
            ),
            "observations": state.observations.as_list(),
            "accepted_evidence": state.citations.accepted_evidence(),
            "citations": state.citations.as_list(),
            "error": error_payload,
        }
        trace_path = self.trace.finish(payload)
        error = AgentRunError(
            code,
            message,
            state=state,
            trace_path=trace_path,
            details=(dict(details) if details is not None else {}),
        )
        self._last_result = None
        self._last_error = error
        if cause is not None:
            raise error from cause
        raise error

    def last_run_summary(self) -> str:
        """Return a compact summary for the REPL's ``/last`` command."""

        if self._last_result is not None:
            result = self._last_result
            return (
                f"status={result.answer.status} "
                f"stop_reason={result.stop_reason} "
                f"actions={result.state.agent_action_count} "
                f"trace={result.trace_path or 'disabled'}"
            )
        if self._last_error is not None:
            trace = self._last_error.trace_path or "disabled"
            return (
                f"status=failed stop_reason={self._last_error.code} "
                f"trace={trace}"
            )
        return "No Agent run has completed."


__all__ = ["AgentOrchestrator", "AgentRunError", "AgentRunResult"]

"""Deterministic tests for the bounded ReAct orchestrator."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from examples.react_agent.config import RuntimeSettings
from examples.react_agent.contracts import (
    AnswerBlock,
    FinalAnswer,
    NodeRef,
    QueryPlan,
    ToolCall,
    ToolObservation,
)
from examples.react_agent.model_client import ModelTurn
from examples.react_agent.orchestrator import AgentOrchestrator, AgentRunError
from examples.react_agent.state import AgentRunState, CandidatePool


REVISION = "sha256:" + "a" * 64


def _node_ref() -> dict[str, object]:
    return {"doc_id": "doc-a", "node_id": "n1", "document_revision": REVISION}


def _plan() -> QueryPlan:
    return QueryPlan(standalone_query="rewritten", required_aspects=["answer"])


def _tool_turn(name: str, call_id: str, **arguments: object) -> ModelTurn:
    return ModelTurn(
        tool_calls=(ToolCall(call_id=call_id, name=name, arguments=arguments),),
        final_answer=None,
        output_items=(
            {
                "type": "function_call",
                "name": name,
                "call_id": call_id,
                "arguments": json.dumps(arguments),
            },
        ),
        input_tokens=1,
        output_tokens=1,
    )


def _answer(text: str, evidence_ids: list[str], *, status: str = "answered") -> ModelTurn:
    if status == "answered":
        answer = FinalAnswer(
            status="answered",
            answer_blocks=[
                AnswerBlock(
                    text=text,
                    evidence_ids=evidence_ids,
                    claim_type="direct",
                )
            ],
            covered_aspects=["answer"],
            missing_aspects=[],
        )
    else:
        answer = FinalAnswer(
            status="insufficient_evidence",
            answer_blocks=[],
            limitations=[text],
            covered_aspects=[],
            missing_aspects=["answer"],
        )
    return ModelTurn(
        tool_calls=(),
        final_answer=answer,
        output_items=(),
        input_tokens=1,
        output_tokens=1,
    )


class ScriptedModel:
    def __init__(self, turns: list[ModelTurn]) -> None:
        self.turns = list(turns)
        self.repair_count = 0
        self.plan_repair_count = 0
        self.answer_repair_count = 0
        self.forced_finalize_count = 0
        self.plan_error: str | None = None

    def plan_question(self, question: str) -> QueryPlan:
        if self.plan_error is not None:
            error = self.plan_error
            self.plan_error = None
            raise ValueError(error)
        return _plan()

    def repair_plan(self, question: str, error: str) -> QueryPlan:
        self.plan_repair_count += 1
        return _plan()

    def initial_replay(
        self, question: str, query_plan: QueryPlan, bootstrap: ToolObservation
    ) -> list[dict[str, object]]:
        return [{"role": "user", "content": question}]

    def decide(
        self, replay: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> ModelTurn:
        if not self.turns:
            raise AssertionError("No scripted model turn")
        return self.turns.pop(0)

    def repair_turn(
        self,
        error: str,
        replay: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> ModelTurn:
        self.repair_count += 1
        return self.decide(replay, tools)

    def repair_answer(
        self,
        error: str,
        replay: list[dict[str, object]],
        observations: list[dict[str, object]],
    ) -> ModelTurn:
        self.answer_repair_count += 1
        return self.decide(replay, [])

    def forced_finalize(self, replay: list[dict[str, object]]) -> ModelTurn:
        self.forced_finalize_count += 1
        return self.decide(replay, [])

    @staticmethod
    def append_model_output(
        replay: list[dict[str, object]], output_items: tuple[dict[str, object], ...]
    ) -> None:
        replay.extend(output_items)

    @staticmethod
    def append_tool_result(
        replay: list[dict[str, object]],
        *,
        call_id: str,
        payload: dict[str, object],
        images: list[dict[str, object]],
    ) -> None:
        replay.append(
            {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(payload),
            }
        )


@dataclass(frozen=True, slots=True)
class Call:
    name: str
    arguments: dict[str, object]


class ScriptedTools:
    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.search_call_count = 0

    def specs(self) -> list[dict[str, object]]:
        return [{"type": "function", "name": "search_documents", "parameters": {}}]

    def search_documents(
        self,
        state: AgentRunState,
        *,
        query: str,
        purpose: str,
        mode: str,
        decision_summary: str,
        step: int,
    ) -> ToolObservation:
        self.search_call_count += 1
        pool_id = state.next_pool_id()
        hits = [
            {
                "doc_id": "doc-a",
                "node_id": f"n{index}",
                "document_revision": REVISION,
                "rank": index,
            }
            for index in range(1, 13)
        ]
        pool = CandidatePool(pool_id, query, purpose, hits)
        state.candidate_pools[pool_id] = pool
        first = pool.take_next(5)
        for hit in first:
            state.refs.add_node(
                NodeRef.model_validate(
                    {
                        "doc_id": hit["doc_id"],
                        "node_id": hit["node_id"],
                        "document_revision": hit["document_revision"],
                    }
                )
            )
        return ToolObservation(
            payload={"pool_id": pool_id, "candidates": first},
            made_progress=True,
        )

    def execute(
        self,
        name: str,
        arguments: dict[str, object],
        state: AgentRunState,
        *,
        step: int,
    ) -> ToolObservation:
        self.calls.append(Call(name, arguments))
        if name == "inspect_more_candidates":
            pool = state.candidate_pools[str(arguments["pool_id"])]
            candidates = pool.take_next(int(arguments["count"]))
            return ToolObservation(
                payload={"pool_id": pool.pool_id, "candidates": candidates},
                made_progress=bool(candidates),
            )
        if name == "read_node_text":
            observation, _created = state.observations.add({
                "kind": "text",
                "text": "Rollback safely.",
                "citation_sources": [
                    {
                        "source_kind": "markdown_lines",
                        "doc_id": "doc-a",
                        "document_revision": REVISION,
                        "document_name": "Guide.md",
                        "node_id": "n1",
                        "start_line": 1,
                        "end_line": 2,
                    }
                ],
            })
            return ToolObservation(
                payload={"evidence": [observation]},
                made_progress=True,
            )
        return ToolObservation(payload={"tool": name}, made_progress=True)


def _orchestrator(scripted_model, scripted_tools, trace_recorder, **limits):
    runtime = RuntimeSettings(
        max_agent_actions=limits.get("max_actions", 12),
        max_no_progress_actions=limits.get("max_no_progress", 3),
        candidate_batch_size=5,
    )
    return AgentOrchestrator(scripted_model, scripted_tools, trace_recorder, runtime)


def test_run_question_bootstraps_search_then_reads_text_and_answers(
    trace_recorder,
):
    model = ScriptedModel(
        [
            _tool_turn(
                "read_node_text",
                "call_1",
                node_refs=[_node_ref()],
                decision_summary="read evidence",
            ),
            _answer("Rollback safely.", ["obs_001"]),
        ]
    )
    tools = ScriptedTools()
    result = _orchestrator(model, tools, trace_recorder).run_question("How?")
    assert result.answer.status == "answered"
    assert [call.name for call in tools.calls] == ["read_node_text"]
    assert tools.search_call_count == 1
    assert result.state.agent_action_count == 1


def test_invalid_multi_call_is_repaired_once(trace_recorder):
    model = ScriptedModel(
        [
            ModelTurn(
                tool_calls=(
                    ToolCall(call_id="a", name="x", arguments={}),
                    ToolCall(call_id="b", name="y", arguments={}),
                ),
                final_answer=None,
                output_items=(),
                input_tokens=1,
                output_tokens=1,
            ),
            _answer("No evidence.", [], status="insufficient_evidence"),
        ]
    )
    tools = ScriptedTools()
    result = _orchestrator(model, tools, trace_recorder).run_question("question")
    assert model.repair_count == 1
    assert result.answer.status == "insufficient_evidence"
    payload = json.loads(result.trace_path.read_text(encoding="utf-8"))
    model_errors = [
        event for event in payload["events"] if event["event"] == "model_error"
    ]
    assert model_errors[0]["phase"] == "react"
    assert model_errors[0]["error"]["message"] == (
        "Each ReAct turn must contain only one tool call"
    )


def test_invalid_query_plan_is_repaired_once(trace_recorder):
    model = ScriptedModel([_answer("No evidence.", [], status="insufficient_evidence")])
    model.plan_error = "required_aspects is missing"
    tools = ScriptedTools()
    result = _orchestrator(model, tools, trace_recorder).run_question("question")
    assert model.plan_repair_count == 1
    assert result.state.query_plan is not None
    assert tools.search_call_count == 1


def test_no_progress_limit_forces_one_tool_free_finalize(trace_recorder):
    turns = [
        _tool_turn(
            "inspect_more_candidates",
            "call_1",
            pool_id="pool_001",
            count=3,
            decision_summary="inspect first window",
        ),
        _tool_turn(
            "inspect_more_candidates",
            "call_2",
            pool_id="pool_001",
            count=4,
            decision_summary="inspect second window",
        ),
        *[
            _tool_turn(
                "inspect_more_candidates",
                f"call_{index}",
                pool_id="pool_001",
                count=5,
                decision_summary="inspect exhausted",
                evidence_assessment={"missing_aspects": [f"attempt {index}"]},
            )
            for index in range(3, 6)
        ],
    ]
    turns.append(_answer("Pool exhausted.", [], status="insufficient_evidence"))
    model = ScriptedModel(turns)
    tools = ScriptedTools()
    result = _orchestrator(model, tools, trace_recorder).run_question("question")
    assert result.stop_reason == "no_progress_limit"
    assert model.forced_finalize_count == 1
    assert result.state.no_progress_count == 3


def test_invalid_citation_is_repaired_once(trace_recorder):
    model = ScriptedModel(
        [
            _tool_turn(
                "read_node_text",
                "call_1",
                node_refs=[_node_ref()],
                decision_summary="read evidence",
            ),
            _answer("Unsupported.", ["obs_999"]),
            _answer("Supported.", ["obs_001"]),
        ]
    )
    tools = ScriptedTools()
    result = _orchestrator(model, tools, trace_recorder).run_question("question")
    assert result.answer.answer_blocks[0].evidence_ids == ["obs_001"]
    assert result.state.citations.require_evidence("obs_001")[0].citation_id == "cite_001"
    assert model.answer_repair_count == 1


def test_failed_answer_repair_preserves_original_validation_error(trace_recorder):
    invalid_repair = ModelTurn(
        tool_calls=(),
        final_answer=None,
        output_items=(),
        input_tokens=1,
        output_tokens=1,
    )
    model = ScriptedModel(
        [
            _tool_turn(
                "read_node_text",
                "call_1",
                node_refs=[_node_ref()],
                decision_summary="read evidence",
            ),
            _answer("Unsupported.", ["obs_999"]),
            invalid_repair,
        ]
    )
    tools = ScriptedTools()

    with pytest.raises(AgentRunError) as raised:
        _orchestrator(model, tools, trace_recorder).run_question("question")

    assert raised.value.code == "citation_validation_error"
    assert raised.value.details == {
        "original_error": {
            "type": "ValueError",
            "message": "Unknown observation_id: obs_999",
        },
        "repair_error": {
            "type": "ValueError",
            "message": "Finalization must return one answer and no tool calls",
        },
    }
    payload = json.loads(raised.value.trace_path.read_text(encoding="utf-8"))
    assert payload["result"]["error"]["details"] == raised.value.details
    errors = [event for event in payload["events"] if event["event"] == "model_error"]
    assert errors[-1]["error"] == raised.value.details["original_error"]
    assert errors[-1]["repair_error"] == raised.value.details["repair_error"]


def test_action_limit_forces_tool_free_finalize(trace_recorder):
    turns = [
        _tool_turn(
            "inspect_more_candidates",
            f"call_{index}",
            pool_id="pool_001",
            count=1,
            decision_summary=f"attempt {index}",
        )
        for index in range(1, 4)
    ]
    turns.append(_answer("Limit reached.", [], status="insufficient_evidence"))
    model = ScriptedModel(turns)
    tools = ScriptedTools()
    result = _orchestrator(
        model,
        tools,
        trace_recorder,
        max_actions=3,
        max_no_progress=12,
    ).run_question("question")

    assert result.stop_reason == "action_limit"
    assert result.state.agent_action_count == 3
    assert model.forced_finalize_count == 1

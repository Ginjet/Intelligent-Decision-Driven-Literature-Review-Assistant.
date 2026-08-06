from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, RecentTurn, ResolvedTurnContext, ResearchLimits, TurnRequest
from pageindex_agent.infrastructure.model_adapter import ModelTurnSession
from pageindex_agent.infrastructure.openai_transport import OpenAITransport
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep, ModelStepInput, ModelToolOutput, ModelUsage
from pageindex_agent.research.contracts import LedgerItemInput, ResearchLedger, SubmitAnswerArguments
from pageindex_agent.research.state import EvidenceLedger, ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools
from pageindex_agent.research.graph import ResearchTurnRunner

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="md",
                doc_name="notes.md",
                line_count=20,
            )
        ],
    )


class ManyHits(FakeResearch):
    def search(self, query, doc_ids, *, levels=None, top_k=20):
        self.calls.append("search")
        return {
            "mode_used": "bm25",
            "visible_top_k": 1,
            "document_hits": [],
            "node_hits": [
                self.list_hit(f"{index:04d}") for index in range(1, 5)
            ],
            "warnings": [],
            "diagnostics": {"channels": ["bm25"]},
        }


def test_result_set_continuation_is_local_and_keeps_hidden_hits_out_of_context():
    context = ResearchContext.create(_request())
    research = ManyHits()
    tools = ResearchTools(research, context, formal=True)

    first = tools.execute(
        "search",
        {"call_id": "call_1", "objective": "find it", "query": "q", "research_item_ids": []},
    )
    continuation_id = first["continuation"]["continuation_id"]
    second = tools.execute(
        "continue_result",
        {"objective": "show more", "continuation_id": continuation_id, "research_item_ids": []},
    )

    assert research.calls.count("search") == 1
    assert first["result_set_id"] == second["result_set_id"]
    assert first["handles"][0]["ref"]["node_id"] == "0001"
    assert second["handles"][0]["ref"]["node_id"] == "0002"
    assert "0004" not in str(context.model_context())
    with pytest.raises(ResearchContractError, match="already consumed"):
        context.continuations.consume(continuation_id)


def test_evidence_ledger_chunks_without_truncation_and_deduplicates_text():
    ledger = EvidenceLedger(max_chunk_chars=4)
    first = ledger.add(
        source_kind="markdown_lines",
        source_ref={"doc_id": "doc_1", "start_line": 1, "end_line": 1},
        content="abcdefghij",
        created_call_id="call_1",
    )
    again = ledger.add(
        source_kind="markdown_lines",
        source_ref={"doc_id": "doc_1", "start_line": 1, "end_line": 1},
        content="abcdefghij",
        created_call_id="call_2",
    )

    assert [item.content for item in first] == ["abcd", "efgh", "ij"]
    assert [item.observation_id for item in again] == [item.observation_id for item in first]
    assert first[0].metadata["part_count"] == 3


def test_visual_source_requires_being_shown_before_findings_are_citable():
    request = _request().model_copy(
        update={"documents": [request_document.model_copy(update={"document_type": "pdf", "page_count": 1}) for request_document in _request().documents]}
    )
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=True, formal=True)
    source = tools.execute("view_page", {"objective": "view", "doc_id": "doc_1", "physical_page": 1})
    source_id = source["observations"][0]["observation_id"]

    rejected = tools.execute("record_visual_findings", {"objective": "read chart", "source_observation_id": source_id, "findings": [{"finding_type": "description", "text": "A chart", "location_hint": "center"}]})
    assert rejected["error"]["code"] == "invalid_evidence_reference"
    context.mark_visual_source_shown([source_id])
    finding = tools.execute("record_visual_findings", {"objective": "read chart", "source_observation_id": source_id, "findings": [{"finding_type": "description", "text": "A chart", "location_hint": "center"}]})
    assert finding["observations"][0]["parent_observation_id"] == source_id


def test_visual_finding_citation_resolves_to_its_rendered_source():
    request = _request().model_copy(
        update={"documents": [document.model_copy(update={"document_type": "pdf", "page_count": 1}) for document in _request().documents]}
    )
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=True, formal=True)
    source = tools.execute("view_page", {"objective": "view", "doc_id": "doc_1", "physical_page": 1})
    source_id = source["observations"][0]["observation_id"]
    context.mark_visual_source_shown([source_id])
    finding = tools.execute(
        "record_visual_findings",
        {
            "objective": "read chart",
            "source_observation_id": source_id,
            "findings": [{"finding_type": "description", "text": "A chart", "location_hint": "center"}],
        },
    )
    finding_id = finding["observations"][0]["observation_id"]
    context.control.set_ledger(
        ResearchLedger(
            ledger_id="ledger_1",
            version=1,
            items=[LedgerItemInput.model_validate({
                "item_id": "visual_1",
                "kind": "research_item",
                "requirement": "describe the chart",
                "source_text": None,
                "normalized_requirement": None,
                "research_question": "What is shown?",
                "evidence_requirement": "visual finding",
                "lifecycle": "terminal",
                "disposition": "supported",
                "evidence_ids": [finding_id],
                "missing": "",
                "completion_basis": "The page was viewed and a visual finding was recorded.",
            })],
        )
    )

    result = ResearchTurnRunner._finalize_submission(
        context,
            SubmitAnswerArguments(
                research_status="complete",
                answer_blocks=[{"text": "A chart", "evidence_ids": [finding_id], "claim_type": "direct"}],
                research_item_dispositions=[{"item_id": "visual_1", "disposition": "supported", "completion_basis": "The page was viewed and a visual finding was recorded.", "evidence_ids": [finding_id], "missing": ""}],
                limitations=[],
                missing_aspects=[],
            ),
        )

    assert result.citations[0].source_kind == "rendered_page"
    assert result.citations[0].physical_page == 1



def test_terminal_schema_keeps_research_status_separate_from_outcome():
    with pytest.raises(ValueError):
        SubmitAnswerArguments(research_status="partial", answer_blocks=[], missing_aspects=[])
    valid = SubmitAnswerArguments(
        research_status="insufficient",
        answer_blocks=[],
        research_item_dispositions=[],
        limitations=["not found"],
        missing_aspects=[],
    )
    assert valid.research_status == "insufficient"


class NativeScriptedSession:
    vision = False

    def __init__(self):
        self.step = 0
        self.inputs = []

    def configure_turn(self, request, context, *, tools=()):
        self.tools = tools

    def next_step(self, step_input):
        self.inputs.append(step_input)
        self.step += 1
        if self.step == 1:
            return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="ledger_1", name="manage_research_ledger", arguments={"objective": "track", "action": "create", "items": [{"item_id": "research_1", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []}),))
        if self.step == 2:
            return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="search_1", name="search", arguments={"objective": "find it", "query": "q", "research_item_ids": []}),))
        if self.step == 3:
            return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="read_1", name="read_text", arguments={"objective": "read it", "handles": ["h_001"], "research_item_ids": []}),))
        if self.step == 4:
            observation_id = self.inputs[-1].tool_outputs[0].result["observations"][0]["observation_id"]
            return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="ledger_2", name="manage_research_ledger", arguments={"objective": "close", "action": "revise", "items": [{"item_id": "research_1", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [observation_id], "missing": "", "completion_basis": "read current text"}], "audit_events": [{"event_id": "ledger_2", "version": 2, "operation": "revise", "affected_item_ids": ["research_1"], "replacement_item_ids": [], "note": "close"}]}),))
        observation_id = next(
            output.result["observations"][0]["observation_id"]
            for step_input in reversed(self.inputs)
            for output in step_input.tool_outputs
            if output.result.get("observations")
        )
        return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="answer_1", name="submit_answer", arguments={
            "research_status": "complete",
            "answer_blocks": [{"text": "The deadline is 30 June.", "evidence_ids": [observation_id], "history_message_ids": [], "claim_type": "direct"}],
            "research_item_dispositions": [{"item_id": "research_1", "disposition": "supported", "completion_basis": "read current text", "evidence_ids": [observation_id], "missing": ""}], "limitations": [], "missing_aspects": [],
        }),))

    def close(self):
        pass


def test_runner_uses_native_function_calls_and_direct_terminal_submission():
    session = NativeScriptedSession()
    progress = []
    result = ResearchTurnRunner(FakeResearch(), lambda: session).run(_request(), progress.append)
    assert result.research_status == "complete"
    assert result.outcome == "answered"
    assert [call.name for call in session.inputs[0].tool_outputs] == []
    assert len(session.inputs) == 5
    search_action = next(event for event in progress if event.kind == "action" and event.tool_name == "search")
    assert search_action.message == "正在查找：find it"
    assert search_action.objective == "find it"
    read_evidence = next(event for event in progress if event.kind == "evidence" and event.tool_name == "read_text")
    assert read_evidence.observation_count == 1
    assert read_evidence.locator == {"documents": ["notes.md"], "lineRanges": [{"start": 2, "end": 4}], "sourceKinds": ["markdown_lines"]}


class ContextBudgetSession:
    vision = False

    def __init__(self, *, hard: bool = False):
        self.inputs = []
        self.step = 0
        self.hard = hard

    def configure_turn(self, request, context, *, tools=()):
        self.tools = tools

    def next_step(self, step_input):
        self.inputs.append(step_input)
        self.step += 1
        if self.step == 1:
            return ModelStep(
                status="completed",
                function_calls=(
                    ModelFunctionCall(
                        call_id="ledger_1",
                        name="manage_research_ledger",
                        arguments={
                            "objective": "track",
                            "action": "create",
                            "items": [{"item_id": "context_item", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}],
                            "audit_events": [],
                        },
                    ),
                ),
                usage=ModelUsage(input_tokens=80 if self.hard else 1, output_tokens=1, total_tokens=81 if self.hard else 2),
            )
        if self.hard:
            raise AssertionError("the hard context limit must prevent another model request")
        if self.step == 2:
            return ModelStep(
                status="completed",
                function_calls=(ModelFunctionCall(call_id="read_1", name="read_text", arguments={"objective": "read it", "doc_id": "doc_1", "document_revision": REVISION, "start_line": 1, "end_line": 1, "research_item_ids": []}),),
                usage=ModelUsage(input_tokens=5, output_tokens=1, total_tokens=6),
            )
        observation_id = next(output.result["observations"][0]["observation_id"] for item in reversed(self.inputs) for output in item.tool_outputs if output.result.get("observations"))
        if self.step == 3:
            return ModelStep(status="completed", function_calls=(ModelFunctionCall(call_id="ledger_2", name="manage_research_ledger", arguments={"objective": "close", "action": "revise", "items": [{"item_id": "context_item", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [observation_id], "missing": "", "completion_basis": "The text observation answers q."}], "audit_events": [{"event_id": "ledger_2", "version": 2, "operation": "revise", "affected_item_ids": ["context_item"], "replacement_item_ids": [], "note": "close"}]}),))
        return ModelStep(
            status="completed",
            function_calls=(
                ModelFunctionCall(
                    call_id="answer_1",
                    name="submit_answer",
                    arguments={
                        "research_status": "complete",
                        "answer_blocks": [{"text": "The deadline is 30 June.", "evidence_ids": [observation_id], "history_message_ids": [], "claim_type": "direct"}],
                        "research_item_dispositions": [{"item_id": "context_item", "disposition": "supported", "completion_basis": "The text observation answers q.", "evidence_ids": [observation_id], "missing": ""}],
                        "limitations": [],
                        "missing_aspects": [],
                    },
                ),
            ),
            usage=ModelUsage(input_tokens=5, output_tokens=1, total_tokens=6),
        )

    def close(self):
        pass


def test_context_budget_soft_limit_enters_finalization():
    request = _request().model_copy(
        update={
            "limits": ResearchLimits(
                context_window_tokens=100,
                max_output_tokens=10,
                protocol_margin_tokens=10,
                finalization_margin_tokens=20,
                turn_input_soft_limit=5,
                turn_input_hard_limit=90,
            )
        }
    )
    session = ContextBudgetSession()

    result = ResearchTurnRunner(FakeResearch(), lambda: session).run(request)

    assert result.research_status == "complete"
    assert session.inputs[2].must_finalize is True
    assert session.inputs[2].operation == "finalization"


def test_context_budget_hard_limit_returns_explicit_failure_without_next_request():
    request = _request().model_copy(
        update={
            "limits": ResearchLimits(
                context_window_tokens=100,
                max_output_tokens=10,
                protocol_margin_tokens=10,
                finalization_margin_tokens=20,
                turn_input_soft_limit=5,
                turn_input_hard_limit=90,
            )
        }
    )
    session = ContextBudgetSession(hard=True)

    with pytest.raises(ResearchContractError, match="context limit") as error:
        ResearchTurnRunner(FakeResearch(), lambda: session).run(request)

    assert error.value.code == "context_limit"
    assert session.step == 1


def test_context_budget_reserves_unknown_visual_input_before_hard_limit():
    from pageindex_agent.model_contracts import ModelContextBudget

    budget = ModelContextBudget(
        context_window_tokens=100,
        max_output_tokens=10,
        protocol_margin_tokens=10,
        finalization_margin_tokens=20,
        turn_input_soft_limit=5,
        turn_input_hard_limit=90,
    )
    budget.record(ModelUsage(input_tokens=79))

    assert budget.hard_exhausted is False
    assert budget.hard_exhausted_with_images(1) is True


class CaptureResponses:
    def __init__(self):
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(
            id="resp_1",
            status="completed",
            output_text="",
            output=[SimpleNamespace(type="function_call", call_id="call_1", name="search", arguments='{"objective":"q","query":"q","research_item_ids":[]}')],
            usage=SimpleNamespace(input_tokens=10, output_tokens=2, total_tokens=12),
        )


def test_model_session_preserves_all_native_function_calls():
    capture = CaptureResponses()
    capture.create = lambda **kwargs: SimpleNamespace(
        id="resp_1",
        status="completed",
        output_text="",
        output=[
            SimpleNamespace(type="function_call", call_id="call_1", name="search", arguments='{"objective":"q","query":"q","research_item_ids":[]}'),
            SimpleNamespace(type="function_call", call_id="call_2", name="inspect", arguments='{"objective":"inspect","handles":[],"doc_id":null,"node_id":null,"document_revision":null,"cursor":null,"limit":null,"token_budget":1,"research_item_ids":[]}'),
        ],
        usage=SimpleNamespace(input_tokens=10, output_tokens=2, total_tokens=12),
    )
    profile = ModelProfile(model="model")
    session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)), profile)
    session.configure_turn(_request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[])

    step = session.next_step(ModelStepInput())

    assert [call.call_id for call in step.function_calls] == ["call_1", "call_2"]


def test_model_session_keeps_completed_turns_as_an_exact_append_only_prefix():
    first_context = ResolvedTurnContext(
        dialogue_act="new_topic",
        resolved_question="What is the method?",
        active_document_ids=["doc_1"],
        active_topic="method",
        confidence=1.0,
    )
    first = RecentTurn(
        turn_id="turn_1",
        user_message_id="msg_user_1",
        assistant_message_id="msg_assistant_1",
        user_content="What is the method?",
        assistant_content="The method is X.",
        resolved_context=first_context,
    )
    second_context = ResolvedTurnContext(
        dialogue_act="follow_up",
        resolved_question="notes: What evidence supports it?",
        active_document_ids=["doc_1"],
        active_topic="supporting evidence",
        antecedent_turn_id="turn_1",
        confidence=0.95,
    )
    second_request = _request().model_copy(
        update={
            "turn_id": "turn_2",
            "user_message_id": "msg_user_2",
            "question": "What evidence supports it?",
            "recent_turns": [first],
            "public_history": [first],
            "resolved_context": second_context,
        }
    )
    profile = ModelProfile(model="model")
    second_session = ModelTurnSession(
        OpenAITransport(profile, "key", client=SimpleNamespace(responses=CaptureResponses())),
        profile,
    )
    second_session.configure_turn(
        second_request,
        ResearchContext.create(second_request).model_context(),
        tools=[],
    )

    second = RecentTurn(
        turn_id="turn_2",
        user_message_id="msg_user_2",
        assistant_message_id="msg_assistant_2",
        user_content="What evidence supports it?",
        assistant_content="Page 3 supports it.",
        resolved_context=second_context,
    )
    third_context = second_context.model_copy(
        update={
            "resolved_question": "notes: Which table shows it?",
            "active_topic": "supporting table",
            "antecedent_turn_id": "turn_2",
        }
    )
    third_request = _request().model_copy(
        update={
            "turn_id": "turn_3",
            "user_message_id": "msg_user_3",
            "question": "Which table shows it?",
            "recent_turns": [first, second],
            "public_history": [first, second],
            "resolved_context": third_context,
        }
    )
    third_session = ModelTurnSession(
        OpenAITransport(profile, "key", client=SimpleNamespace(responses=CaptureResponses())),
        profile,
    )
    third_session.configure_turn(
        third_request,
        ResearchContext.create(third_request).model_context(),
        tools=[],
    )

    assert third_session._base_input[: len(second_session._base_input)] == second_session._base_input
    assert third_session._prompt_cache_key == second_session._prompt_cache_key
    payload_types = [
        json.loads(item["content"][0]["text"])["type"]
        for item in third_session._base_input
    ]
    assert payload_types == [
        "allowed_scope",
        "user_turn",
        "assistant_turn",
        "user_turn",
        "assistant_turn",
        "user_turn",
    ]


def test_formal_nested_tool_schemas_are_strict_and_explicit():
    context = ResearchContext.create(_request())
    schemas = {item["name"]: item for item in ResearchTools(FakeResearch(), context, vision=True, formal=True).schemas()}

    checklist_item = schemas["manage_research_ledger"]["parameters"]["properties"]["items"]["items"]
    visual_finding = schemas["record_visual_findings"]["parameters"]["properties"]["findings"]["items"]

    assert checklist_item["additionalProperties"] is False
    assert set(checklist_item["required"]) == set(checklist_item["properties"])
    assert visual_finding["additionalProperties"] is False
    assert set(visual_finding["required"]) == set(visual_finding["properties"])


def test_terminal_tool_schemas_are_strict_and_explicit():
    answer_schema = ResearchTurnRunner._submit_schema()["parameters"]
    clarification_schema = ResearchTurnRunner._clarification_schema()["parameters"]

    for item_schema in (
        answer_schema["properties"]["answer_blocks"]["items"],
        answer_schema["properties"]["research_item_dispositions"]["items"],
    ):
        assert item_schema["additionalProperties"] is False
        assert set(item_schema["required"]) == set(item_schema["properties"])
    assert clarification_schema["additionalProperties"] is False


@pytest.mark.parametrize(
    ("provider", "base_url"),
    [
        ("openai", "https://api.openai.com/v1"),
        ("openai", "https://tkapi.pw/v1"),
        ("openai-compatible", "https://api.openai.com/v1"),
        ("deepseek", "https://api.deepseek.com"),
    ],
)
def test_native_responses_provider_request_policy(provider, base_url):
    capture = CaptureResponses()
    profile = ModelProfile(provider=provider, model="model", base_url=base_url)
    session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)), profile)
    session.configure_turn(_request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[])
    step = session.next_step(ModelStepInput())
    request = capture.requests[0]

    assert step.function_calls[0].call_id == "call_1"
    assert request["input"]
    if provider == "openai":
        assert request["store"] is False
        assert request["reasoning"]["context"] == "all_turns"
    else:
        assert "store" not in request
        assert "context" not in request["reasoning"]
    assert "max_output_tokens" in request


def test_responses_can_omit_provider_output_limit():
    capture = CaptureResponses()
    profile = ModelProfile(
        provider="openai",
        model="model",
        base_url="https://tkapi.pw/v1",
        send_max_output_tokens=False,
    )
    session = ModelTurnSession(
        OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)),
        profile,
    )
    session.configure_turn(
        _request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[]
    )

    session.next_step(ModelStepInput())

    assert "max_output_tokens" not in capture.requests[0]


def test_compatibility_replay_drops_reasoning_items_and_provider_fields():
    capture = CaptureResponses()
    profile = ModelProfile(provider="openai", model="model", responses_replay_mode="tool_compatibility")
    transport = OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture))

    transport.responses_step(
        instructions="research",
        base_input=[{"role": "user", "content": []}],
        replay_items=[
            {"type": "reasoning", "id": "rs_1", "encrypted_content": "hidden"},
            {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "search", "arguments": "{}", "namespace": "hidden"},
            {"type": "function_call_output", "call_id": "call_1", "output": "{}", "extra": "hidden"},
        ],
        step_input=ModelStepInput(),
        tools=[],
        prompt_cache_key="probe",
    )

    replay = capture.requests[0]["input"][1:]
    assert [item["type"] for item in replay] == ["function_call", "function_call_output"]
    assert set(replay[0]) == {"type", "id", "call_id", "name", "arguments"}
    assert set(replay[1]) == {"type", "call_id", "output"}


def test_model_session_appends_tool_outputs_before_next_step():
    capture = CaptureResponses()
    profile = ModelProfile(model="model")
    session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)), profile)
    session.configure_turn(_request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[])
    session.next_step(ModelStepInput())
    session.next_step(ModelStepInput(tool_outputs=(ModelToolOutput(call_id="call_1", name="search", result={"status": "progress"}),)))
    input_items = capture.requests[1]["input"]
    outputs = [item for item in input_items if item.get("type") == "function_call_output"]
    assert len(outputs) == 1
    assert outputs[0]["call_id"] == "call_1"

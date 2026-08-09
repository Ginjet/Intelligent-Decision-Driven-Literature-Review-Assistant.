from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.model_adapter import ModelTurnSession
from pageindex_agent.infrastructure.openai_transport import OpenAITransport
from pageindex_agent.model_contracts import ModelContextBudget, ModelStepInput, ModelToolOutput, ModelUsage
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ObservationRegistry, ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=20)],
    )


def _open_task(tools: ResearchTools):
    tools.execute("manage_research_ledger", {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "answer q"}], "updates": []})


class ManyHits(FakeResearch):
    def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
        self.calls.append("search")
        return {"mode_used": "fusion_rerank", "visible_top_k": 1, "document_hits": [], "node_hits": [self.list_hit(f"{index:04d}") for index in range(1, 5)], "warnings": [], "diagnostics": {"reranker": {"used": True}}}


class MixedHits(FakeResearch):
    def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
        self.calls.append("search")
        self.search_scopes.append(list(doc_ids))
        return {
            "mode_used": "fusion_rerank",
            "visible_top_k": 2,
            "document_hits": [
                {"doc_id": "doc_1", "document_revision": REVISION, "match_level": "document", "rank": index}
                for index in range(1, 11)
            ],
            "node_hits": [self.list_hit(f"{index:04d}") for index in range(1, 6)],
            "warnings": [],
            "diagnostics": {"reranker": {"used": True}},
        }


def test_result_set_continuation_is_local_and_keeps_hidden_hits_out_of_context():
    context = ResearchContext.create(_request())
    tools = ResearchTools(ManyHits(), context, formal=True)
    _open_task(tools)
    first = tools.execute("search", {"call_id": "call_1", "objective": "find it", "bm25_query": "q", "semantic_query": "q", "evidence_task_ids": ["et_001"]})
    continuation_id = first["continuation"]["continuation_id"]
    second = tools.execute("continue_result", {"objective": "show more", "continuation_id": continuation_id, "evidence_task_ids": ["et_001"]})
    assert first["result_set_id"] == second["result_set_id"]
    assert first["handles"][0]["ref"]["node_id"] == "0001"
    assert second["handles"][0]["ref"]["node_id"] == "0002"
    assert "0004" not in str(context.model_context())
    with pytest.raises(ResearchContractError, match="already consumed"):
        context.continuations.consume(continuation_id)


def test_document_matches_are_metadata_without_handles_and_never_limit_node_page():
    context = ResearchContext.create(_request())
    tools = ResearchTools(MixedHits(), context, formal=True)
    _open_task(tools)

    first = tools.execute("search", {"call_id": "call_1", "objective": "find it", "bm25_query": "q", "semantic_query": "q", "evidence_task_ids": ["et_001"]})
    document_matches = [item for item in first["navigation"] if item["kind"] == "document_match"]
    handles = first["handles"]

    assert first["status"] == "progress"
    assert len(document_matches) == 10
    assert all(set(item) == {"kind", "doc_id", "document_name", "rank", "match_level"} for item in document_matches)
    assert all("handle" not in item for item in document_matches)
    assert len(handles) == 2
    assert all(item["kind"] == "candidate" for item in handles)
    assert {item["handle"] for item in handles} == {item.handle_id for item in context.handles.items.values() if item.active}
    assert all(item.kind == "candidate" for item in context.handles.items.values() if item.active)


def test_continuation_is_node_only_and_hidden_nodes_stay_out_of_context():
    context = ResearchContext.create(_request())
    tools = ResearchTools(MixedHits(), context, formal=True)
    _open_task(tools)

    first = tools.execute("search", {"call_id": "call_1", "objective": "find it", "bm25_query": "q", "semantic_query": "q", "evidence_task_ids": ["et_001"]})
    assert first["continuation"]["remaining"] == 3
    second = tools.execute("continue_result", {"objective": "more", "continuation_id": first["continuation"]["continuation_id"], "evidence_task_ids": ["et_001"]})
    assert [item["ref"]["node_id"] for item in second["handles"]] == ["0003", "0004"]
    assert not [item for item in second["navigation"] if item["kind"] == "document_match"]
    assert second["continuation"]["remaining"] == 1

    projected = context.result_set_context()[0]
    assert projected["document_match_count"] == 10
    assert projected["node_candidate_count"] == 5
    assert projected["exposed_node_count"] == 4
    assert [item["node_id"] for item in projected["visible_hits"]] == ["0001", "0002", "0003", "0004"]
    assert "0005" not in str(projected)

    third = tools.execute("continue_result", {"objective": "last", "continuation_id": second["continuation"]["continuation_id"], "evidence_task_ids": ["et_001"]})
    assert [item["ref"]["node_id"] for item in third["handles"]] == ["0005"]
    assert third["continuation"] is None


def test_observation_registry_deduplicates_immutable_current_evidence():
    registry = ObservationRegistry()
    values = {"source_kind": "markdown_lines", "source_ref": {"doc_id": "doc_1", "document_revision": REVISION, "start_line": 1, "end_line": 1}, "text": "abcdefghij", "document_name": "notes.md"}
    first, created = registry.add(**values)
    second, reused = registry.add(**values)
    assert created is True
    assert reused is False
    assert first.observation_id == second.observation_id == "obs_001"
    assert registry.items[first.observation_id].text == "abcdefghij"


def test_visual_source_requires_being_shown_before_findings_are_citable():
    request = _request().model_copy(update={"documents": [DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="notes.pdf", page_count=1)]})
    context = ResearchContext.create(request)
    tools = ResearchTools(FakeResearch(), context, vision=True, formal=True)
    _open_task(tools)
    source = tools.execute("view_page", {"objective": "view", "doc_id": "doc_1", "physical_page": 1, "evidence_task_ids": ["et_001"]})
    source_id = source["observations"][0]["observation_id"]
    rejected = tools.execute("record_visual_findings", {"objective": "read chart", "source_observation_id": source_id, "findings": [{"finding_type": "description", "text": "A chart", "location_hint": "center"}], "evidence_task_ids": ["et_001"]})
    assert rejected["error"]["code"] == "invalid_evidence_reference"
    context.mark_visual_source_shown([source_id])
    finding = tools.execute("record_visual_findings", {"objective": "read chart", "source_observation_id": source_id, "findings": [{"finding_type": "description", "text": "A chart", "location_hint": "center"}], "evidence_task_ids": ["et_001"]})
    assert finding["observations"][0]["parent_observation_id"] == source_id


def test_terminal_schema_contains_only_answer_blocks_and_limitations():
    schema = ResearchTurnRunner._submit_schema()["parameters"]
    assert set(schema["properties"]) == {"answer_blocks", "limitations"}
    assert set(schema["required"]) == set(schema["properties"])
    block = schema["properties"]["answer_blocks"]["items"]
    assert set(block["properties"]) == {"text", "source", "evidence_ids", "history_message_ids", "history_citation_refs"}
    assert schema["properties"]["answer_blocks"]["minItems"] == 1
    assert "current_evidence uses evidence_ids only" in block["properties"]["source"]["description"]
    assert "claim_type" not in str(schema)


def test_formal_nested_tool_schemas_are_strict_and_explicit():
    context = ResearchContext.create(_request())
    schemas = {item["name"]: item for item in ResearchTools(FakeResearch(), context, vision=True, formal=True).schemas()}
    ledger_item = schemas["manage_research_ledger"]["parameters"]["properties"]["new_items"]["items"]
    visual_finding = schemas["record_visual_findings"]["parameters"]["properties"]["findings"]["items"]
    assert ledger_item["additionalProperties"] is False
    assert set(ledger_item["required"]) == set(ledger_item["properties"])
    assert visual_finding["additionalProperties"] is False
    assert set(visual_finding["required"]) == set(visual_finding["properties"])
    inspect = schemas["inspect"]["parameters"]["properties"]
    assert inspect["handles"]["minItems"] == 1
    assert inspect["doc_id"]["enum"] == [None, "doc_1"]
    assert {"document_revision", "cursor", "limit", "token_budget"}.isdisjoint(inspect)
    search = schemas["search"]["parameters"]
    assert search["required"] == ["objective", "bm25_query", "semantic_query", "doc_ids", "evidence_task_ids"]
    assert "query" not in search["properties"]
    assert search["properties"]["bm25_query"]["maxLength"] == 1000
    assert search["properties"]["semantic_query"]["maxLength"] == 1000
    assert search["properties"]["doc_ids"]["type"] == ["array", "null"]
    assert search["properties"]["doc_ids"]["items"]["enum"] == ["doc_1"]
    assert search["properties"]["doc_ids"]["minItems"] == 1
    assert search["properties"]["doc_ids"]["uniqueItems"] is True
    evidence_tasks = inspect["evidence_task_ids"]
    assert evidence_tasks["items"]["pattern"] == "^et_[0-9]{3,}$"
    ledger_status = schemas["manage_research_ledger"]["parameters"]["properties"]["updates"]["items"]["properties"]["status"]
    assert "For rr_* use satisfied/unsatisfied/cancelled" in ledger_status["description"]


def test_context_budget_reserves_unknown_visual_input_before_hard_limit():
    budget = ModelContextBudget(context_window_tokens=100, max_output_tokens=10, protocol_margin_tokens=10, finalization_margin_tokens=20, turn_input_soft_limit=5, turn_input_hard_limit=90)
    budget.record(ModelUsage(input_tokens=79))
    assert budget.hard_exhausted is False
    assert budget.hard_exhausted_with_images(1) is True


class CaptureResponses:
    def __init__(self, output=None):
        self.requests = []
        self.output = output or [SimpleNamespace(type="function_call", call_id="call_1", name="search", arguments=json.dumps({"objective": "q", "bm25_query": "q", "semantic_query": "q", "evidence_task_ids": ["et_001"]}))]

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(id="resp_1", status="completed", output_text="", output=self.output, usage=SimpleNamespace(input_tokens=10, output_tokens=2, total_tokens=12))


def test_model_session_preserves_all_native_function_calls():
    capture = CaptureResponses(output=[
        SimpleNamespace(type="function_call", call_id="call_1", name="search", arguments=json.dumps({"objective": "q", "bm25_query": "q", "semantic_query": "q", "evidence_task_ids": ["et_001"]})),
        SimpleNamespace(type="function_call", call_id="call_2", name="inspect", arguments=json.dumps({"objective": "inspect", "handles": [], "doc_id": None, "node_id": None, "evidence_task_ids": ["et_001"]})),
    ])
    profile = ModelProfile(model="model")
    session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)), profile)
    session.configure_turn(_request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[])
    step = session.next_step(ModelStepInput())
    assert [call.call_id for call in step.function_calls] == ["call_1", "call_2"]


def test_model_session_keeps_completed_turns_as_an_append_only_prefix():
    profile = ModelProfile(model="model")
    first_request = _request()
    first_session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=CaptureResponses())), profile)
    first_session.configure_turn(first_request, ResearchContext.create(first_request).model_context(), tools=[])
    second_request = first_request.model_copy(update={"turn_id": "turn_2", "question": "follow up", "recent_turns": []})
    second_session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=CaptureResponses())), profile)
    second_session.configure_turn(second_request, ResearchContext.create(second_request).model_context(), tools=[])
    assert second_session._base_input[-1]["content"][0]["text"] != first_session._base_input[-1]["content"][0]["text"]


@pytest.mark.parametrize("provider", ["openai", "openai-compatible", "deepseek"])
def test_native_responses_provider_request_policy(provider):
    capture = CaptureResponses()
    profile = ModelProfile(provider=provider, model="model", base_url="https://api.example.test/v1")
    session = ModelTurnSession(OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)), profile)
    session.configure_turn(_request(), {"scope": {}, "recent_context": {}, "capabilities": {}}, tools=[])
    session.next_step(ModelStepInput())
    request = capture.requests[0]
    assert request["input"]
    assert "max_output_tokens" in request
    if provider == "openai":
        assert request["store"] is False
    else:
        assert "store" not in request


def test_compatibility_replay_drops_reasoning_items_and_provider_fields():
    capture = CaptureResponses()
    profile = ModelProfile(provider="openai", model="model", responses_replay_mode="tool_compatibility")
    OpenAITransport(profile, "key", client=SimpleNamespace(responses=capture)).responses_step(
        instructions="research",
        base_input=[{"role": "user", "content": []}],
        replay_items=[{"type": "reasoning", "id": "rs_1", "encrypted_content": "hidden"}, {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "search", "arguments": "{}", "namespace": "hidden"}, {"type": "function_call_output", "call_id": "call_1", "output": "{}", "extra": "hidden"}],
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
    outputs = [item for item in capture.requests[1]["input"] if item.get("type") == "function_call_output"]
    assert len(outputs) == 1
    assert outputs[0]["call_id"] == "call_1"

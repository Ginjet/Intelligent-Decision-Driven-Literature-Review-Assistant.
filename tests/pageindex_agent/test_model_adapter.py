from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.model_adapter import (
    InvalidModelOutput,
    ModelAdapter,
    ModelTurnSession,
    _DECISION_SCHEMA,
    _FINAL_ANSWER_SCHEMA,
)
from pageindex_agent.infrastructure.openai_transport import ProviderReply
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conversation_1",
        question="Find the deadline.",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md")],
    )


def test_decision_schema_is_strict_and_has_mutually_exclusive_payload_slots():
    assert set(_DECISION_SCHEMA["required"]) == set(_DECISION_SCHEMA["properties"])
    assert set(_FINAL_ANSWER_SCHEMA["required"]) == set(_FINAL_ANSWER_SCHEMA["properties"])
    assert "action" in _DECISION_SCHEMA["properties"]
    assert "clarification" in _DECISION_SCHEMA["properties"]


def _assert_strict_objects(schema: object, path: str = "schema") -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            properties = schema.get("properties", {})
            assert schema.get("additionalProperties") is False, f"{path} allows extra properties"
            assert set(schema.get("required", [])) == set(properties), f"{path} has optional properties"
            for name, value in properties.items():
                _assert_strict_objects(value, f"{path}.{name}")
        for key, value in schema.items():
            if key != "properties":
                _assert_strict_objects(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            _assert_strict_objects(value, f"{path}[{index}]")


def test_formal_research_schemas_are_provider_strict_recursively():
    request = _request()
    context = ResearchContext.create(request)
    tool_schemas = ResearchTools(object(), context, formal=True).schemas()
    schemas = [
        _DECISION_SCHEMA,
        _FINAL_ANSWER_SCHEMA,
        ResearchTurnRunner._submit_schema()["parameters"],
        ResearchTurnRunner._clarification_schema()["parameters"],
        *[item["parameters"] for item in tool_schemas],
    ]
    for index, schema in enumerate(schemas):
        _assert_strict_objects(schema, f"schema[{index}]")


def test_model_session_parses_native_tool_call_with_objective():
    class DecisionTransport:
        def __init__(self):
            self.kwargs = None

        def complete(self, **kwargs):
            self.kwargs = kwargs
            return ProviderReply(text="{}", parsed={}, tool_calls=[{"call_id": "call_1", "name": "search", "arguments": {"objective": "find deadline", "query": "deadline"}}], usage={})

    transport = DecisionTransport()
    session = ModelTurnSession(transport, ModelProfile(model="gpt-test"))
    decision = session.decide(_request(), {"research_state": {"observations": []}}, tools=[{"name": "search"}])
    assert decision.action == "tool"
    assert decision.tool_calls[0].arguments["objective"] == "find deadline"
    assert transport.kwargs["schema_name"] == "research_decision"
    assert transport.kwargs["tools"][0]["name"] == "search"


def test_model_session_normalizes_provider_tool_name_and_nullable_arguments():
    class ProviderTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="{}",
                parsed={},
                tool_calls=[
                    {
                        "call_id": "call_1",
                        "name": "functions.view_asset",
                        "arguments": {
                            "objective": "inspect the figure",
                            "handles": [],
                            "node_id": "null",
                        },
                    }
                ],
                usage={},
            )

    decision = ModelTurnSession(ProviderTransport(), ModelProfile(model="gpt-test")).decide(_request(), {})
    assert decision.tool_calls[0].name == "view_asset"
    assert decision.tool_calls[0].arguments["handles"] is None
    assert decision.tool_calls[0].arguments["node_id"] is None


def test_model_session_parses_answer_and_history_recall():
    class FinalTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="final",
                parsed={
                    "action": "answer",
                    "tool_calls": [],
                    "final_answer": {
                        "status": "answered",
                        "answer_blocks": [{"text": "The previous answer said X.", "evidence_ids": [], "history_message_ids": ["msg_1"], "claim_type": "history_recall"}],
                        "limitations": [],
                        "missing_aspects": [],
                    },
                    "clarification": None,
                },
                tool_calls=[],
                usage={},
            )

    decision = ModelTurnSession(FinalTransport(), ModelProfile(model="gpt-test")).decide(_request(), {})
    assert decision.action == "answer"
    assert decision.final_answer is not None
    assert decision.final_answer.answer_blocks[0].claim_type == "history_recall"


def test_model_session_normalizes_serialized_tool_arguments():
    class StructuredTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="structured",
                parsed={
                    "action": "tool",
                    "tool_calls": [
                        {
                            "call_id": "call_1",
                            "name": "search",
                            "arguments": json.dumps({"objective": "find deadline", "query": "deadline"}),
                        }
                    ],
                    "final_answer": None,
                    "clarification": None,
                },
                tool_calls=[],
                usage={},
            )

    decision = ModelTurnSession(StructuredTransport(), ModelProfile(model="gpt-test")).decide(_request(), {})
    assert decision.action == "tool"
    assert decision.tool_calls[0].arguments == {"objective": "find deadline", "query": "deadline"}


def test_model_session_assigns_call_id_when_structured_provider_omits_it():
    class CompatibilityTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="structured",
                parsed={
                    "action": "tool",
                    "tool_calls": [
                        {
                            "name": "search",
                            "arguments": json.dumps({"objective": "find deadline", "query": "deadline"}),
                        }
                    ],
                    "final_answer": None,
                    "clarification": None,
                },
                tool_calls=[],
                usage={},
            )

    decision = ModelTurnSession(CompatibilityTransport(), ModelProfile(model="gpt-test")).decide(_request(), {})
    assert decision.tool_calls[0].call_id == "call_1"


def test_invalid_decision_can_be_reported_for_bounded_repair():
    class InvalidTransport:
        def complete(self, **kwargs):
            return ProviderReply(text="invalid", parsed={"action": "unsupported"}, tool_calls=[], usage={})

    session = ModelTurnSession(InvalidTransport(), ModelProfile(model="gpt-test"))
    with pytest.raises(InvalidModelOutput) as raised:
        session.decide(_request(), {})
    assert raised.value.raw_output == {"action": "unsupported"}


def test_repair_normalizes_serialized_tool_arguments():
    class RepairTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="repaired",
                parsed={
                    "action": "tool",
                    "tool_calls": [
                        {
                            "call_id": "call_1",
                            "name": "search",
                            "arguments": json.dumps({"objective": "find deadline", "query": "deadline"}),
                        }
                    ],
                    "final_answer": None,
                    "clarification": None,
                },
                tool_calls=[],
                usage={},
            )

    decision = ModelTurnSession(RepairTransport(), ModelProfile(model="gpt-test")).repair_structured_output(
        "decision", {"action": "invalid"}
    )
    assert decision.action == "tool"
    assert decision.tool_calls[0].arguments["query"] == "deadline"


def test_attachment_lifecycle_is_turn_local():
    session = ModelTurnSession(SimpleNamespace(complete=lambda **kwargs: None), ModelProfile(model="gpt-test", vision=True))
    session.add_attachment("att_1", "image/png", "iVBORw0KGgo=")
    assert session.attachments_for(["att_1"])[0]["media_type"] == "image/png"
    session.close()
    assert session.attachments_for(["att_1"]) == []


def test_model_adapter_forwards_retry_policy():
    adapter = ModelAdapter(ModelProfile(model="gpt-test"), "key", timeout_seconds=45, retry_attempts=2, retry_backoff_seconds=0.25)
    assert adapter.transport.retry_attempts == 2
    assert adapter.transport.retry_backoff_seconds == 0.25

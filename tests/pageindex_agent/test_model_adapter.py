from __future__ import annotations

from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.model_adapter import (
    InvalidModelOutput,
    ModelAdapter,
    ModelTurnSession,
    _FINAL_ANSWER_SCHEMA,
    _PLAN_SCHEMA,
)
from pageindex_agent.infrastructure import openai_transport
from pageindex_agent.infrastructure.openai_transport import (
    OpenAITransport,
    ProviderError,
    ProviderReply,
)


class ResponsesAPI:
    def __init__(self, output_text='{"kind":"plan"}'):
        self.calls = []
        self.output_text = output_text

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_text=self.output_text, usage=None)


class ResponsesFunctionCallAPI:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            output_text="I will call the search tool.",
            output=[
                {
                    "type": "function_call",
                    "call_id": "call_123",
                    "name": "search",
                    "arguments": '{"query":"revenue"}',
                }
            ],
            usage=SimpleNamespace(input_tokens=4, output_tokens=3, total_tokens=7),
        )


class ChatAPI:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"kind":"plan"}', tool_calls=[]))], usage=None)


def test_agent_response_schemas_are_strict_responses_schemas():
    assert set(_PLAN_SCHEMA["required"]) == set(_PLAN_SCHEMA["properties"])
    assert set(_FINAL_ANSWER_SCHEMA["required"]) == set(
        _FINAL_ANSWER_SCHEMA["properties"]
    )
    assert "tool_calls" not in _FINAL_ANSWER_SCHEMA["properties"]
    assert "clarification" not in _FINAL_ANSWER_SCHEMA["properties"]


def test_responses_projection_is_stored_false_and_keeps_image_block():
    api = ResponsesAPI()
    profile = ModelProfile(
        model="gpt-test",
        wire_api="responses",
        reasoning_effort="xhigh",
        vision=True,
    )
    transport = OpenAITransport(profile, "key", client=SimpleNamespace(responses=api))

    transport.complete(system_prompt="system", user_prompt="prompt", schema_name="test", schema={"type": "object"}, images=[{"media_type": "image/png", "data_base64": "abc"}])

    kwargs = api.calls[0]
    assert kwargs["store"] is False
    assert kwargs["reasoning"] == {"effort": "xhigh"}
    assert kwargs["input"][0]["content"][1]["type"] == "input_image"
    assert "data_base64" not in str(kwargs)


def test_responses_normalizes_object_schema_wrapper_in_provider_output():
    api = ResponsesAPI('{"type":"object","properties":{"kind":"plan"}}')
    transport = OpenAITransport(
        ModelProfile(model="gpt-test", wire_api="responses"),
        "key",
        client=SimpleNamespace(responses=api),
    )

    reply = transport.complete(
        system_prompt="system",
        user_prompt="prompt",
        schema_name="test",
        schema={"type": "object"},
    )

    assert reply.parsed == {"kind": "plan"}


def test_default_openai_client_disables_implicit_retries(monkeypatch: pytest.MonkeyPatch):
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(openai_transport, "OpenAI", FakeOpenAI)
    OpenAITransport(ModelProfile(model="gpt-test"), "key", timeout_seconds=45)

    assert captured["timeout"] == 45
    assert captured["max_retries"] == 0
    assert captured["default_headers"] == {"User-Agent": "PageIndexAgent/0.1"}


def test_model_adapter_forwards_retry_policy_to_transport():
    api = ResponsesAPI()
    adapter = ModelAdapter(
        ModelProfile(model="gpt-test"),
        "key",
        client=SimpleNamespace(responses=api),
        timeout_seconds=45,
        retry_attempts=2,
        retry_backoff_seconds=0.25,
    )

    assert adapter.transport.retry_attempts == 2
    assert adapter.transport.retry_backoff_seconds == 0.25


def test_transport_retries_failed_provider_calls_with_bounded_attempts():
    class FlakyResponsesAPI:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("temporary provider failure")
            return SimpleNamespace(output_text='{"kind":"plan"}', usage=None)

    api = FlakyResponsesAPI()
    retries = []
    transport = OpenAITransport(
        ModelProfile(model="gpt-test"),
        "key",
        client=SimpleNamespace(responses=api),
        retry_attempts=3,
        retry_backoff_seconds=0,
    )

    transport.complete(
        system_prompt="system",
        user_prompt="prompt",
        schema_name="test",
        schema={"type": "object"},
        retry_callback=lambda attempt, total: retries.append((attempt, total)),
    )

    assert api.calls == 3
    assert retries == [(2, 3), (3, 3)]


def test_transport_stops_after_configured_retry_attempts():
    class FailingResponsesAPI:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            raise RuntimeError("provider is unavailable")

    api = FailingResponsesAPI()
    retries = []
    transport = OpenAITransport(
        ModelProfile(model="gpt-test"),
        "key",
        client=SimpleNamespace(responses=api),
        retry_attempts=2,
        retry_backoff_seconds=0,
    )

    with pytest.raises(ProviderError):
        transport.complete(
            system_prompt="system",
            user_prompt="prompt",
            schema_name="test",
            schema={"type": "object"},
            retry_callback=lambda attempt, total: retries.append((attempt, total)),
        )

    assert api.calls == 2
    assert retries == [(2, 2)]


def test_transport_does_not_retry_non_retryable_provider_status():
    class ForbiddenResponsesAPI:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            error = RuntimeError("blocked")
            error.status_code = 403
            error.request_id = "req-forbidden"
            error.body = {"error_name": "browser_signature_banned"}
            raise error

    api = ForbiddenResponsesAPI()
    retries = []
    transport = OpenAITransport(
        ModelProfile(model="gpt-test"),
        "key",
        client=SimpleNamespace(responses=api),
        retry_attempts=3,
        retry_backoff_seconds=0,
    )

    with pytest.raises(ProviderError) as raised:
        transport.complete(
            system_prompt="system",
            user_prompt="prompt",
            schema_name="test",
            schema={"type": "object"},
            retry_callback=lambda attempt, total: retries.append((attempt, total)),
        )

    assert api.calls == 1
    assert retries == []
    assert raised.value.status_code == 403
    assert raised.value.request_id == "req-forbidden"
    assert raised.value.error_name == "browser_signature_banned"
    assert raised.value.retryable is False


def test_transport_retries_retryable_provider_status():
    class BadGatewayThenSuccessAPI:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                error = RuntimeError("bad gateway")
                error.status_code = 502
                error.request_id = "req-bad-gateway"
                raise error
            return SimpleNamespace(output_text='{"kind":"plan"}', usage=None)

    api = BadGatewayThenSuccessAPI()
    retries = []
    transport = OpenAITransport(
        ModelProfile(model="gpt-test"),
        "key",
        client=SimpleNamespace(responses=api),
        retry_attempts=3,
        retry_backoff_seconds=0,
    )

    transport.complete(
        system_prompt="system",
        user_prompt="prompt",
        schema_name="test",
        schema={"type": "object"},
        retry_callback=lambda attempt, total: retries.append((attempt, total)),
    )

    assert api.calls == 2
    assert retries == [(2, 3)]


def test_deepseek_responses_uses_common_store_policy_and_rejects_images():
    api = ResponsesAPI()
    profile = ModelProfile(provider="deepseek", model="deepseek-v4-flash", wire_api="responses", vision=False)
    transport = OpenAITransport(profile, "key", client=SimpleNamespace(responses=api))
    transport.complete(system_prompt="system", user_prompt="prompt", schema_name="test", schema={"type": "object"})
    assert api.calls[0]["store"] is False
    with pytest.raises(ProviderError):
        transport.complete(system_prompt="system", user_prompt="prompt", schema_name="test", schema={"type": "object"}, images=[{"media_type": "image/png", "data_base64": "abc"}])


def test_deepseek_responses_uses_the_common_schema_projection():
    api = ResponsesAPI()
    profile = ModelProfile(provider="deepseek", model="deepseek-v4-flash", wire_api="responses")
    transport = OpenAITransport(profile, "key", client=SimpleNamespace(responses=api))
    schema = {
        "type": "object",
        "properties": {
            "required_value": {"type": "string"},
            "optional_value": {"type": "string"},
        },
        "required": ["required_value"],
    }
    parameters = {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
        "additionalProperties": False,
    }

    transport.complete(
        system_prompt="system",
        user_prompt="prompt",
        schema_name="test",
        schema=schema,
        tools=[
            {
                "name": "inspect",
                "parameters": parameters,
            }
        ],
    )

    kwargs = api.calls[0]
    assert kwargs["store"] is False
    assert kwargs["text"]["format"]["schema"] == schema
    assert kwargs["tools"][0]["parameters"] == parameters


def test_model_session_uses_native_tool_calls_without_decision_envelope():
    class DecisionTransport:
        def __init__(self):
            self.kwargs = None

        def complete(self, **kwargs):
            self.kwargs = kwargs
            return ProviderReply(
                text="wire payload",
                parsed={},
                tool_calls=[
                    {
                        "call_id": "call_1",
                        "name": "search_documents",
                        "arguments": {"query": "framework"},
                    }
                ],
                usage={},
            )

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conversation_1",
        question="Find the framework diagram.",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision="sha256:" + "a" * 64,
                document_type="pdf",
                doc_name="sample.pdf",
            )
        ],
    )
    transport = DecisionTransport()
    session = ModelTurnSession(
        transport,
        ModelProfile(model="gpt-test", wire_api="responses"),
    )

    decision = session.decide(
        request,
        {"plan": {}, "observations": [], "capabilities": {"vision_enabled": False}},
        tools=[
            {
                "name": "search_documents",
                "parameters": {"type": "object"},
            }
        ],
    )

    assert decision.action == "tool"
    assert decision.tool_calls[0].arguments == {"query": "framework"}
    assert decision.final_answer is None
    assert transport.kwargs["tools"][0]["name"] == "search_documents"
    assert "search_documents" not in transport.kwargs["user_prompt"]


def test_model_session_parses_final_answer_without_empty_action_fields():
    class FinalTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="final",
                parsed={
                    "status": "answered",
                    "answer_blocks": [
                        {
                            "text": "The deadline is 30 June.",
                            "evidence_ids": ["obs_001"],
                            "claim_type": "direct",
                        }
                    ],
                    "limitations": [],
                    "missing_aspects": [],
                },
                tool_calls=[],
                usage={},
            )

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conversation_1",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
    )
    session = ModelTurnSession(
        FinalTransport(),
        ModelProfile(model="gpt-test", wire_api="responses"),
    )

    decision = session.decide(
        request,
        {"observations": [], "capabilities": {"vision_enabled": False}},
    )

    assert decision.action == "answer"
    assert decision.final_answer is not None
    assert decision.final_answer.answer_blocks[0].evidence_ids == ["obs_001"]


def test_invalid_final_answer_keeps_only_parsed_value_for_bounded_repair():
    class InvalidFinalTransport:
        def complete(self, **kwargs):
            return ProviderReply(
                text="invalid final",
                parsed={"status": "unsupported"},
                tool_calls=[],
                usage={},
            )

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conversation_1",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
    )
    session = ModelTurnSession(
        InvalidFinalTransport(),
        ModelProfile(model="gpt-test", wire_api="responses"),
    )

    with pytest.raises(InvalidModelOutput) as raised:
        session.decide(
            request,
            {"observations": [], "capabilities": {"vision_enabled": False}},
        )

    assert raised.value.raw_output == {"status": "unsupported"}


def test_responses_function_call_output_is_normalized_with_usage():
    api = ResponsesFunctionCallAPI()
    profile = ModelProfile(model="gpt-test", wire_api="responses")
    transport = OpenAITransport(
        profile,
        "key",
        client=SimpleNamespace(responses=api),
    )

    reply = transport.complete(
        system_prompt="system",
        user_prompt="prompt",
        schema_name="test",
        schema={"type": "object"},
    )

    assert reply.tool_calls == [
        {
            "call_id": "call_123",
            "name": "search",
            "arguments": {"query": "revenue"},
        }
    ]
    assert reply.parsed == {}
    assert reply.usage == {
        "input_tokens": 4,
        "output_tokens": 3,
        "total_tokens": 7,
    }


def test_chat_projection_is_explicit():
    api = ChatAPI()
    profile = ModelProfile(model="chat-test", wire_api="chat_completions", vision=False)
    transport = OpenAITransport(profile, "key", client=SimpleNamespace(chat=SimpleNamespace(completions=api)))

    transport.complete(system_prompt="system", user_prompt="prompt", schema_name="test", schema={"type": "object"})

    assert api.calls[0]["messages"][0]["role"] == "system"
    assert "response_format" in api.calls[0]

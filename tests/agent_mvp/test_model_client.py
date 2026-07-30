from __future__ import annotations

from dataclasses import replace

import pytest

from examples.react_agent.config import ModelSettings
from examples.react_agent.contracts import QueryPlan, ToolObservation
from examples.react_agent.model_client import (
    OpenAIChatModelClient,
    ModelSchemaError,
)


class FakeChatCompletionsTransport:
    def __init__(self) -> None:
        self.responses: list[dict[str, object]] = []
        self.requests: list[dict[str, object]] = []

    def queue_text(self, value: str) -> None:
        self.queue_output(
            [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": value}],
                }
            ]
        )

    def queue_output(self, output: list[dict[str, object]]) -> None:
        tool_calls = []
        content = None
        for item in output:
            if item.get("type") == "function_call":
                tool_calls.append(
                    {
                        "id": item.get("call_id"),
                        "type": "function",
                        "function": {
                            "name": item.get("name"),
                            "arguments": item.get("arguments"),
                        },
                    }
                )
            elif item.get("type") == "message":
                parts = item.get("content")
                if isinstance(parts, list) and parts:
                    content = parts[0].get("text")
        self.responses.append(
            {
                "choices": [
                    {
                        "finish_reason": "tool_calls" if tool_calls else "stop",
                        "message": {
                            "role": "assistant",
                            "content": content,
                            "tool_calls": tool_calls or None,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    def create(self, **request: object) -> object:
        self.requests.append(dict(request))
        if not self.responses:
            raise AssertionError("No queued model response")
        return self.responses.pop(0)


@pytest.fixture
def transport() -> FakeChatCompletionsTransport:
    return FakeChatCompletionsTransport()


@pytest.fixture
def settings() -> ModelSettings:
    return ModelSettings(
        model="gpt-test",
        base_url="https://proxy.example/v1",
        wire_api="chat_completions",
        reasoning_effort="xhigh",
        store=False,
        api_key="secret",
        tool_calling=True,
        vision=True,
    )


def test_plan_question_parses_strict_query_plan(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_text(
        '{"standalone_query":"rollback procedure","required_aspects":["procedure"],'
        '"preserved_terms":["rollback"],"subqueries":[],'
        '"lexical_sensitive":false,"visual_intent":false}'
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    plan = client.plan_question("How do I roll back?")

    assert plan.standalone_query == "rollback procedure"
    request = transport.requests[0]
    assert "store" not in request
    assert request["reasoning_effort"] == "xhigh"
    assert request["response_format"]["type"] == "json_schema"
    assert request["messages"][0]["role"] == "system"


def test_reasoning_is_omitted_when_effort_is_none(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_text(
        '{"standalone_query":"question","required_aspects":["answer"]}'
    )
    client = OpenAIChatModelClient(
        replace(settings, reasoning_effort=None), transport=transport
    )

    client.plan_question("question")

    assert "reasoning_effort" not in transport.requests[0]


def test_json_object_output_mode_avoids_schema_format(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_text(
        '{"standalone_query":"question","required_aspects":["answer"]}'
    )
    client = OpenAIChatModelClient(
        replace(settings, structured_output="json_object"),
        transport=transport,
    )

    client.plan_question("question")

    request = transport.requests[0]
    assert request["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in request["messages"][0]["content"]
    assert "required_aspects" in request["messages"][0]["content"]


def test_json_object_output_mode_accepts_named_query_plan_wrapper(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_text(
        '{"query_plan":{"standalone_query":"question",'
        '"required_aspects":["answer"]}}'
    )
    client = OpenAIChatModelClient(
        replace(settings, structured_output="json_object"),
        transport=transport,
    )

    plan = client.plan_question("question")

    assert plan.standalone_query == "question"


def test_decide_parses_one_function_call(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_output(
        [
            {
                "type": "function_call",
                "name": "read_node_text",
                "call_id": "call_1",
                "arguments": (
                    '{"node_refs":[],"decision_summary":"read evidence"}'
                ),
            }
        ]
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    turn = client.decide(
        [],
        [
            {
                "type": "function",
                "name": "read_node_text",
                "parameters": {"type": "object"},
            }
        ],
    )

    assert turn.tool_calls[0].name == "read_node_text"
    assert turn.tool_calls[0].call_id == "call_1"
    assert turn.final_answer is None
    assert turn.input_tokens == 10
    assert transport.requests[0]["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_node_text",
                "parameters": {"type": "object"},
            },
        }
    ]


def test_decide_ignores_null_output_text_from_chat_bridge(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_output(
        [
            {
                "type": "function_call",
                "name": "read_node_text",
                "call_id": "call_1",
                "arguments": "{}",
            },
            {
                "type": "message",
                "content": [{"type": "output_text", "text": None}],
            },
        ]
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    turn = client.decide([], [])

    assert len(turn.tool_calls) == 1
    assert turn.final_answer is None


def test_decide_ignores_empty_output_text_from_chat_bridge(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_output(
        [
            {
                "type": "function_call",
                "name": "read_node_text",
                "call_id": "call_1",
                "arguments": "{}",
            },
            {
                "type": "message",
                "content": [{"type": "output_text", "text": ""}],
            },
        ]
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    turn = client.decide([], [])

    assert len(turn.tool_calls) == 1
    assert turn.final_answer is None


@pytest.mark.parametrize("placeholder_text", [None, "", "   "])
def test_append_model_output_drops_empty_chat_bridge_message(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
    placeholder_text: str | None,
) -> None:
    client = OpenAIChatModelClient(settings, transport=transport)
    replay: list[dict[str, object]] = []

    client.append_model_output(
        replay,
        [
            {
                "type": "function_call",
                "name": "read_node_text",
                "call_id": "call_1",
                "arguments": "{}",
            },
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": placeholder_text}
                ],
            },
        ],
    )
    client.append_tool_result(
        replay,
        call_id="call_1",
        payload={"evidence": 1},
        images=[],
    )

    assert [item["type"] for item in replay] == [
        "function_call",
        "function_call_output",
    ]


def test_decide_parses_strict_final_answer(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_text(
        '{"status":"insufficient_evidence","answer_blocks":[],'
        '"limitations":["No direct evidence."],"covered_aspects":[],'
        '"missing_aspects":["answer"],"unresolved_conflicts":[]}'
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    turn = client.decide([], [])

    assert turn.final_answer is not None
    assert turn.final_answer.status == "insufficient_evidence"
    assert turn.tool_calls == ()


def test_decide_rejects_function_call_mixed_with_final_text(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    transport.queue_output(
        [
            {
                "type": "function_call",
                "name": "read_node_text",
                "call_id": "call_1",
                "arguments": "{}",
            },
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": '{"status":"insufficient_evidence"}',
                    }
                ],
            },
        ]
    )
    client = OpenAIChatModelClient(settings, transport=transport)

    with pytest.raises(ModelSchemaError, match="both function calls"):
        client.decide([], [])


def test_append_tool_result_preserves_call_id_and_adds_image(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    client = OpenAIChatModelClient(settings, transport=transport)
    replay: list[dict[str, object]] = []

    client.append_tool_result(
        replay,
        call_id="call_1",
        payload={"evidence": 1},
        images=[
            {
                "media_type": "image/png",
                "data_base64": "aW1hZ2U=",
                "observation_id": "obs_001",
            }
        ],
    )

    assert replay[0] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": '{"evidence":1}',
    }
    assert replay[1]["role"] == "user"
    assert replay[1]["content"][1]["type"] == "input_image"
    assert "aW1hZ2U=" not in replay[0]["output"]


def test_initial_replay_contains_plan_and_bootstrap_without_image_bytes(
    transport: FakeChatCompletionsTransport,
    settings: ModelSettings,
) -> None:
    client = OpenAIChatModelClient(settings, transport=transport)
    plan = QueryPlan(standalone_query="question", required_aspects=["answer"])
    bootstrap = ToolObservation(
        payload={"pool_id": "pool_001", "candidates": []},
        made_progress=True,
    )

    replay = client.initial_replay("question", plan, bootstrap)

    assert replay[0]["role"] == "user"
    assert "pool_001" in replay[0]["content"][0]["text"]

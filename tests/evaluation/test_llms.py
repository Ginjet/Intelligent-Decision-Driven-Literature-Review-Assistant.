"""Contract tests for the protocol-aware judge LLM.

These tests stub the underlying SDK clients, the instructor factory, and Ragas'
base LLM class so no real network, model, or Ragas dependency is required.
They lock the dispatch contract: the wire protocol selects the correct SDK
client, Instructor mode, and request kwargs, and the unified ``agenerate``
calls the Instructor ``.create`` entry with only the allowed parameters.
"""

from __future__ import annotations

import asyncio
import sys
from types import ModuleType
from typing import Any

import pytest

from evaluation.llms import build_protocol_llm


class _Probe:
    ok = True


class _FakeInstructor:
    """Mirrors instructor v2 AsyncInstructor.create(...) entry."""

    def __init__(self, mode: str, client: Any | None = None):
        self.mode = mode
        self.calls: list[dict[str, Any]] = []
        self.client = client

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return _Probe()


class _FakeOpenAI:
    def __init__(self, *args: Any, **kwargs: Any):
        self.args = args
        self.kwargs = kwargs


class _FakeAsyncAnthropic:
    def __init__(self, *args: Any, **kwargs: Any):
        self.args = args
        self.kwargs = kwargs


class _FakeRagasBase:
    """Stand-in for ragas.llms.base.InstructorBaseRagasLLM."""


def _install_fakes() -> None:
    """Install minimal fake modules for openai/anthropic/instructor/ragas."""
    openai = ModuleType("openai")
    openai.AsyncOpenAI = _FakeOpenAI
    anthropic = ModuleType("anthropic")
    anthropic.AsyncAnthropic = _FakeAsyncAnthropic

    mode_mod = ModuleType("instructor.mode")
    mode_mod.Mode = type(
        "Mode",
        (),
        {"RESPONSES_TOOLS": "responses_tools", "JSON": "json", "TOOLS": "tools"},
    )

    instructor = ModuleType("instructor")
    instructor.Mode = mode_mod.Mode

    def fake_from_openai(client, model=None, mode=None):
        return _FakeInstructor(mode, client=client)

    def fake_from_anthropic(client, model=None, mode=None):
        return _FakeInstructor(mode, client=client)

    instructor.from_openai = fake_from_openai
    instructor.from_anthropic = fake_from_anthropic

    ragas = ModuleType("ragas")
    ragas_base = ModuleType("ragas.llms")
    ragas_base_llms = ModuleType("ragas.llms.base")
    ragas_base_llms.InstructorBaseRagasLLM = _FakeRagasBase
    ragas.llms = ragas_base
    ragas_base.base = ragas_base_llms

    sys.modules["openai"] = openai
    sys.modules["anthropic"] = anthropic
    sys.modules["instructor"] = instructor
    sys.modules["instructor.mode"] = mode_mod
    sys.modules["ragas"] = ragas
    sys.modules["ragas.llms"] = ragas_base
    sys.modules["ragas.llms.base"] = ragas_base_llms


@pytest.fixture
def fake_providers(monkeypatch: pytest.MonkeyPatch):
    _install_fakes()
    yield
    for name in (
        "openai",
        "anthropic",
        "instructor",
        "instructor.mode",
        "ragas",
        "ragas.llms",
        "ragas.llms.base",
    ):
        monkeypatch.delitem(sys.modules, name, raising=False)


def _build(protocol: str, **overrides: Any):
    return build_protocol_llm(
        protocol=protocol,
        model=overrides.pop("model", "test-model"),
        api_key="k",
        base_url=overrides.pop("base_url", "https://example.com/v1"),
        temperature=overrides.pop("temperature", 0.0),
        max_tokens=overrides.pop("max_tokens", None),
        **overrides,
    )


def test_llm_is_a_ragas_base_subclass(fake_providers) -> None:
    llm = _build("chat_completions")
    assert isinstance(llm, _FakeRagasBase)


@pytest.mark.parametrize(
    "protocol,expected_mode,client_type",
    [
        ("chat_completions", "json", _FakeOpenAI),
        ("responses", "responses_tools", _FakeOpenAI),
        ("messages", "json", _FakeAsyncAnthropic),
    ],
)
def test_protocol_selects_client_and_instructor_mode(
    fake_providers, protocol: str, expected_mode: str, client_type: type
) -> None:
    llm = _build(protocol)
    llm._ensure_client()
    assert isinstance(llm._instructor.client, client_type)
    assert llm._instructor.mode == expected_mode


def test_chat_completions_uses_std_kwargs(fake_providers) -> None:
    llm = _build("chat_completions", max_tokens=4096)
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    assert call["response_model"] is _Probe
    assert call["temperature"] == 0.0
    assert call["max_tokens"] == 4096


def test_chat_completions_omits_max_tokens_when_unset(fake_providers) -> None:
    llm = _build("chat_completions")
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert "max_tokens" not in call
    assert call["temperature"] == 0.0


def test_responses_uses_output_tokens_kwarg_only(fake_providers) -> None:
    llm = _build("responses", max_tokens=4096)
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert call["response_model"] is _Probe
    assert "temperature" not in call  # reasoning models reject temperature
    assert call["max_output_tokens"] == 4096


def test_responses_omits_output_tokens_when_unset(fake_providers) -> None:
    llm = _build("responses")
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert "max_output_tokens" not in call


def test_messages_uses_anthropic_kwargs(fake_providers) -> None:
    llm = _build("messages", max_tokens=4096)
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    assert call["response_model"] is _Probe
    assert call["max_tokens"] == 4096
    assert call["temperature"] == 0.0


def test_messages_falls_back_to_generous_cap_when_unset(fake_providers) -> None:
    llm = _build("messages")
    asyncio.run(llm.agenerate("hello", _Probe))
    call = llm._instructor.calls[-1]
    assert call["max_tokens"] == 8192  # Anthropic requires max_tokens


def test_messages_strips_v1_from_anthropic_base_url(fake_providers) -> None:
    llm = _build("messages", base_url="https://opencode.ai/zen/go/v1")
    llm._ensure_client()
    # The anthropic SDK appends /v1/messages itself, so the trailing /v1 must be
    # stripped to avoid /v1/v1/messages.
    assert llm._instructor.client.kwargs["base_url"] == "https://opencode.ai/zen/go"


def test_unsupported_protocol_rejected(fake_providers) -> None:
    with pytest.raises(ValueError, match="unsupported wire protocol"):
        _build("bogus")


def test_kimi_models_force_temperature_one(fake_providers) -> None:
    llm = _build("chat_completions", model="kimi-k3")
    asyncio.run(llm.agenerate("hello", _Probe))
    assert llm._instructor.calls[-1]["temperature"] == 1.0


def test_generate_runs_async_in_new_loop(fake_providers) -> None:
    llm = _build("chat_completions")
    result = llm.generate("hello", _Probe)
    assert result.ok
    assert llm._instructor.calls

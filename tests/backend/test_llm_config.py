import asyncio
from types import SimpleNamespace

from index_tree.infrastructure import llm


class _FakeChatCompletions:
    def __init__(self, calls: list[dict[str, object]]) -> None:
        self.calls = calls

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"result":"answer"}'),
                    finish_reason="stop",
                )
            ]
        )


class _FakeOpenAI:
    def __init__(self, calls: list[dict[str, object]], **kwargs: object) -> None:
        self.calls = calls
        self.init_kwargs = kwargs
        self.chat = SimpleNamespace(completions=_FakeChatCompletions(calls))
        self.responses = _FakeResponses(calls)

    def __enter__(self) -> "_FakeOpenAI":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _FakeAsyncOpenAI:
    def __init__(self, calls: list[dict[str, object]], **kwargs: object) -> None:
        self.calls = calls
        self.init_kwargs = kwargs
        self.chat = SimpleNamespace(completions=_FakeAsyncChatCompletions(calls))
        self.responses = _FakeAsyncResponses(calls)

    async def __aenter__(self) -> "_FakeAsyncOpenAI":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class _FakeAsyncChatCompletions:
    def __init__(self, calls: list[dict[str, object]]) -> None:
        self.calls = calls

    async def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"result":"answer"}'),
                    finish_reason="stop",
                )
            ]
        )


class _FakeResponses:
    def __init__(self, calls: list[dict[str, object]]) -> None:
        self.calls = calls

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return SimpleNamespace(output_text='{"result":"answer"}', status="completed")


class _FakeAsyncResponses:
    def __init__(self, calls: list[dict[str, object]]) -> None:
        self.calls = calls

    async def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return SimpleNamespace(output_text='{"result":"answer"}', status="completed")


def test_llm_runtime_profile_uses_unified_settings(monkeypatch) -> None:
    monkeypatch.setattr(
        llm,
        "load_settings",
        lambda: SimpleNamespace(
            llm_base_url="https://proxy.example/v1",
            llm_reasoning_effort="high",
            llm_thinking="enabled",
            llm_store=False,
            llm_timeout=300,
            llm_api_key_env="TEST_LLM_KEY",
            llm_wire_api="responses",
        ),
    )
    monkeypatch.setattr(
        llm,
        "load_project_environment",
        lambda: {"TEST_LLM_KEY": "secret"},
    )

    profile = llm._llm_runtime_profile()

    assert profile == {
        "model": None,
        "base_url": "https://proxy.example/v1",
        "provider": "auto",
        "wire_api": "responses",
        "reasoning_effort": "high",
        "thinking": "enabled",
        "store": False,
        "timeout": 300,
        "api_key": "secret",
    }


def test_chat_completion_kwargs_include_unified_transport_settings() -> None:
    profile = {
        "base_url": "https://proxy.example/v1",
        "reasoning_effort": "high",
        "thinking": "enabled",
        "store": False,
        "api_key": "secret",
    }

    kwargs = llm._chat_completion_kwargs(
        "model", [{"role": "user", "content": "question"}], profile, max_output_tokens=10
    )

    assert kwargs["messages"] == [{"role": "user", "content": "question"}]
    assert kwargs["reasoning_effort"] == "high"
    assert kwargs["extra_body"] == {"thinking": {"type": "enabled"}}
    assert "store" not in kwargs
    assert kwargs["max_tokens"] == 10
    assert kwargs["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "pageindex_enrichment_result",
            "schema": llm._STRICT_RESULT_SCHEMA,
            "strict": True,
        },
    }


def test_deepseek_chat_kwargs_use_json_output_contract() -> None:
    profile = {
        "base_url": "https://api.deepseek.com",
        "provider": "auto",
        "reasoning_effort": "high",
        "thinking": "enabled",
        "store": False,
        "api_key": "secret",
    }

    kwargs = llm._chat_completion_kwargs(
        "deepseek-v4-flash",
        [{"role": "user", "content": "summarize this"}],
        profile,
        max_output_tokens=1024,
    )

    assert kwargs["response_format"] == {"type": "json_object"}
    assert kwargs["max_tokens"] == 1024
    assert "json" in kwargs["messages"][0]["content"].casefold()
    assert '{"result":"example text"}' in kwargs["messages"][0]["content"]


def test_llm_completion_uses_openai_chat_completions(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    clients: list[_FakeOpenAI] = []

    def fake_openai(**kwargs: object) -> _FakeOpenAI:
        client = _FakeOpenAI(calls, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "OpenAI", fake_openai)
    monkeypatch.setattr(
        llm,
        "_llm_runtime_profile",
        lambda: {
            "base_url": "https://api.deepseek.com",
            "reasoning_effort": "high",
            "thinking": "enabled",
            "store": False,
            "timeout": 300,
            "api_key": "secret",
        },
    )

    result = llm.llm_completion("deepseek-v4-pro", "question")

    assert result == "answer"
    assert len(clients) == 1
    assert clients[0].init_kwargs == {
        "api_key": "secret",
        "base_url": "https://api.deepseek.com",
        "timeout": 300.0,
        "max_retries": 0,
        "default_headers": {"User-Agent": "pageindex-agent/0.1"},
    }
    assert calls == [
        {
            "model": "deepseek-v4-pro",
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "question\n\n"
                        "Return only valid JSON (json). Example JSON output: "
                        '{"result":"example text"}. '
                        "If the task specifies another JSON shape, follow that shape exactly."
                    ),
                }
            ],
            "reasoning_effort": "high",
            "extra_body": {"thinking": {"type": "enabled"}},
            "max_tokens": 16384,
            "response_format": {
                "type": "json_object",
            },
        }
    ]


def test_llm_acompletion_disables_implicit_retries(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    clients: list[_FakeAsyncOpenAI] = []

    def fake_async_openai(**kwargs: object) -> _FakeAsyncOpenAI:
        client = _FakeAsyncOpenAI(calls, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "AsyncOpenAI", fake_async_openai)
    monkeypatch.setattr(
        llm,
        "_llm_runtime_profile",
        lambda: {
            "base_url": "https://api.deepseek.com",
            "wire_api": "responses",
            "reasoning_effort": "high",
            "thinking": "enabled",
            "store": False,
            "timeout": 300,
            "api_key": "secret",
        },
    )

    result = asyncio.run(llm.llm_acompletion("deepseek-v4-pro", "question"))

    assert result == "answer"
    assert clients[0].init_kwargs == {
        "api_key": "secret",
        "base_url": "https://api.deepseek.com",
        "timeout": 300.0,
        "max_retries": 0,
        "default_headers": {"User-Agent": "pageindex-agent/0.1"},
    }


def test_llm_acompletion_can_accept_plain_text_for_text_tasks(monkeypatch) -> None:
    class _PlainTextResponses:
        async def create(self, **_kwargs: object) -> object:
            return SimpleNamespace(output_text="plain summary", status="completed")

    class _PlainTextClient:
        def __init__(self, **_kwargs: object) -> None:
            self.responses = _PlainTextResponses()

        async def __aenter__(self) -> "_PlainTextClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(llm, "AsyncOpenAI", _PlainTextClient)
    monkeypatch.setattr(
        llm,
        "_llm_runtime_profile",
        lambda: {
            "base_url": "https://api.deepseek.com",
            "wire_api": "responses",
            "reasoning_effort": "high",
            "thinking": "enabled",
            "store": False,
            "timeout": 300,
            "api_key": "secret",
        },
    )

    result = asyncio.run(
        llm.llm_acompletion(
            "deepseek-v4-flash",
            "summarize this text",
            allow_plain_text=True,
        )
    )

    assert result == "plain summary"


def test_deepseek_responses_omit_unsupported_store() -> None:
    profile = {
        "base_url": "https://api.deepseek.com",
        "provider": "deepseek",
        "reasoning_effort": "high",
        "thinking": "enabled",
        "store": True,
    }

    kwargs = llm._responses_kwargs(
        "deepseek-v4-flash",
        [{"role": "user", "content": "question"}],
        profile,
        max_output_tokens=2048,
    )

    assert "store" not in kwargs
    assert kwargs["max_output_tokens"] == 2048


def test_llm_completion_uses_strict_responses_schema(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    clients: list[_FakeOpenAI] = []

    def fake_openai(**kwargs: object) -> _FakeOpenAI:
        client = _FakeOpenAI(calls, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "OpenAI", fake_openai)
    monkeypatch.setattr(
        llm,
        "_llm_runtime_profile",
        lambda: {
            "base_url": "http://gpt1.yumeapi.cn/v1",
            "wire_api": "responses",
            "reasoning_effort": "",
            "thinking": "",
            "store": False,
            "timeout": 300,
            "api_key": "secret",
        },
    )

    assert llm.llm_completion("gpt-5.6-luna", "question") == "answer"
    assert clients[0].init_kwargs["default_headers"] == {
        "User-Agent": "pageindex-agent/0.1"
    }
    assert calls == [
        {
            "model": "gpt-5.6-luna",
            "input": [
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": "question"}],
                }
            ],
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "pageindex_enrichment_result",
                    "schema": llm._STRICT_RESULT_SCHEMA,
                    "strict": True,
                }
            },
        }
    ]

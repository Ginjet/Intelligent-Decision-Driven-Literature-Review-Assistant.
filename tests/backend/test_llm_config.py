from types import SimpleNamespace

from index_tree.infrastructure import llm


def test_llm_runtime_profile_uses_unified_settings(monkeypatch) -> None:
    monkeypatch.setattr(
        llm,
        "load_settings",
        lambda: SimpleNamespace(
            llm_wire_api="responses",
            llm_base_url="https://proxy.example/v1",
            llm_reasoning_effort="high",
            llm_store=False,
            llm_api_key_env="TEST_LLM_KEY",
        ),
    )
    monkeypatch.setattr(
        llm,
        "load_project_environment",
        lambda: {"TEST_LLM_KEY": "secret"},
    )

    profile = llm._llm_runtime_profile()

    assert profile == {
        "wire_api": "responses",
        "base_url": "https://proxy.example/v1",
        "reasoning_effort": "high",
        "store": False,
        "api_key": "secret",
    }


def test_responses_kwargs_include_unified_transport_settings() -> None:
    profile = {
        "wire_api": "responses",
        "base_url": "https://proxy.example/v1",
        "reasoning_effort": "high",
        "store": False,
        "api_key": "secret",
    }

    kwargs = llm._responses_kwargs("model", [], profile, max_output_tokens=10)

    assert kwargs["base_url"] == "https://proxy.example/v1"
    assert kwargs["api_key"] == "secret"
    assert kwargs["reasoning"] == {"effort": "high"}
    assert kwargs["store"] is False
    assert kwargs["max_output_tokens"] == 10

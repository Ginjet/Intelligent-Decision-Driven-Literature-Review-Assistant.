from __future__ import annotations

from types import SimpleNamespace

from fastapi import Request
from fastapi.testclient import TestClient

from index_tree.api.app import create_app
from index_tree.infrastructure import llm
from index_tree.observability import (
    RequestTrace,
    SessionStore,
    bind_session_trace,
    record_current_event,
)


class MinimalRuntime:
    environment = {"PAGEINDEX_DEBUG_SESSIONS": "true"}

    def preflight(self) -> dict[str, object]:
        return {}

    def close(self) -> None:
        return None


def test_session_store_reconstructs_an_event_timeline(tmp_path) -> None:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    trace = RequestTrace("session-1", "request-1", "turn-1")

    store.record_event(trace, "request.started", method="GET", path="/agent/search")
    with bind_session_trace(store, trace):
        assert record_current_event(
            "service.completed",
            payload={"service": "retrieval", "result_count": 2},
        )
    store.record_event(
        trace,
        "request.completed",
        method="GET",
        path="/agent/search",
        status_code=200,
        duration_ms=12.5,
    )

    result = store.get_session("session-1")
    assert result is not None
    assert result["session"]["request_count"] == 1
    assert [event["event_type"] for event in result["events"]] == [
        "request.started",
        "service.completed",
        "request.completed",
    ]
    assert result["events"][1]["payload"]["result_count"] == 2


def test_http_requests_are_correlated_and_queryable(tmp_path) -> None:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    app = create_app(MinimalRuntime(), session_store=store)

    with TestClient(app) as client:
        response = client.get(
            "/agent/documents",
            headers={
                "X-PageIndex-Session-ID": "conversation-1",
                "X-PageIndex-Turn-ID": "turn-1",
            },
        )
        assert response.status_code == 503
        assert response.headers["X-PageIndex-Session-ID"] == "conversation-1"
        assert response.headers["X-PageIndex-Request-ID"].startswith("req_")

        inspected = client.get("/debug/sessions/conversation-1")
        assert inspected.status_code == 200
        body = inspected.json()

    assert body["session"]["session_id"] == "conversation-1"
    assert body["session"]["error_count"] == 1
    assert body["events"][0]["event_type"] == "request.started"
    assert body["events"][-1]["error_code"] == "service_unavailable"


def test_http_events_store_raw_request_and_response_bodies(tmp_path) -> None:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    app = create_app(MinimalRuntime(), session_store=store)

    async def echo(request: Request) -> dict[str, object]:
        return {"reply": await request.json()}

    app.add_api_route("/observability-echo", echo, methods=["POST"])

    with TestClient(app) as client:
        response = client.post(
            "/observability-echo",
            headers={"X-PageIndex-Session-ID": "raw-session"},
            json={"question": "keep this", "answer": "also keep this"},
        )
        assert response.status_code == 200

    result = store.get_session("raw-session")
    assert result is not None
    started, completed = result["events"]
    assert started["payload"]["request"]["body"] == {
        "question": "keep this",
        "answer": "also keep this",
    }
    assert completed["payload"]["response"]["body"] == {
        "reply": {"question": "keep this", "answer": "also keep this"}
    }


def test_llm_events_store_raw_prompt_and_response(monkeypatch, tmp_path) -> None:
    store = SessionStore(tmp_path / "sessions.sqlite3")
    trace = RequestTrace("session-llm", "request-llm")

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        chat = SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kwargs: SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content='{"result":"answer"}'),
                            finish_reason="stop",
                        )
                    ]
                )
            )
        )

    monkeypatch.setattr(
        llm,
        "_llm_runtime_profile",
        lambda: {
            "base_url": None,
            "reasoning_effort": None,
            "thinking": None,
            "store": False,
            "timeout": 10,
            "api_key": None,
        },
    )
    monkeypatch.setattr(llm, "_openai_client", lambda _profile: FakeClient())

    with bind_session_trace(store, trace):
        assert llm.llm_completion("test-model", "secret prompt") == "answer"

    result = store.get_session("session-llm")
    assert result is not None
    events = result["events"]
    assert [event["event_type"] for event in events] == [
        "llm.started",
        "llm.completed",
    ]
    assert events[0]["payload"]["prompt"] == "secret prompt"
    assert events[1]["payload"]["response"] == "answer"
    assert events[0]["payload"]["prompt_chars"] == len("secret prompt")
    assert events[1]["payload"]["attempts"] == 1

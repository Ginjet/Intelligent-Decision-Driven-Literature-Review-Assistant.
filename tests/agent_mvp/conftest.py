"""Shared deterministic fixtures for the ReAct Agent MVP tests."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import pytest

from examples.react_agent.pageindex_client import TransportResponse
from examples.react_agent.trace import TraceRecorder


@dataclass(frozen=True, slots=True)
class RequestRecord:
    method: str
    path: str
    payload: dict[str, object] | None
    timeout: float


class FakeJsonTransport:
    def __init__(self) -> None:
        self.responses: list[TransportResponse] = []
        self.requests: list[RequestRecord] = []

    def queue(self, status: int, payload: dict[str, object]) -> None:
        self.responses.append(TransportResponse(status=status, payload=payload))

    def request(
        self,
        method: str,
        url: str,
        payload: dict[str, object] | None,
        timeout: float,
    ) -> TransportResponse:
        parsed = urlsplit(url)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.requests.append(
            RequestRecord(
                method=method,
                path=path,
                payload=payload,
                timeout=timeout,
            )
        )
        if not self.responses:
            raise AssertionError("No queued transport response")
        return self.responses.pop(0)


@pytest.fixture
def fake_json_transport() -> FakeJsonTransport:
    return FakeJsonTransport()


@pytest.fixture
def trace_recorder(tmp_path):
    trace = TraceRecorder(
        output_dir=tmp_path,
        console_detail="summary",
        writer=lambda _line: None,
    )
    trace.start_run("test-run")
    return trace

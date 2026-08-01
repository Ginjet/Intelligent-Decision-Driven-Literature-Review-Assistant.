"""Tests for the terminal loop without network or model calls."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import examples.react_agent.cli as cli_module
from examples.react_agent.cli import run_repl
from examples.react_agent.config import (
    AgentConfig,
    ModelSettings,
    PageIndexSettings,
    RuntimeSettings,
    TraceSettings,
)
from examples.react_agent.contracts import FinalAnswer
from examples.react_agent.orchestrator import AgentRunResult
from examples.react_agent.state import AgentRunState


class FakeTrace:
    def __init__(self) -> None:
        self.console_detail = "summary"


class FakeOrchestrator:
    def __init__(self, tmp_path: Path, *, save_trace: bool = True) -> None:
        self.trace = FakeTrace()
        self.questions: list[str] = []
        self.states: list[AgentRunState] = []
        self._trace_path = tmp_path / "fake-run.json" if save_trace else None

    @property
    def states_are_distinct(self) -> bool:
        return len({id(state) for state in self.states}) == len(self.states)

    def run_question(self, question: str) -> AgentRunResult:
        self.questions.append(question)
        state = AgentRunState(
            run_id=f"run-{len(self.states)}",
            original_question=question,
        )
        self.states.append(state)
        answer = FinalAnswer(
            status="insufficient_evidence",
            answer_blocks=[],
            limitations=["test"],
            covered_aspects=[],
            missing_aspects=["answer"],
        )
        return AgentRunResult(
            state=state,
            answer=answer,
            trace_path=self._trace_path,
            stop_reason="insufficient_evidence",
        )

    def last_run_summary(self) -> str:
        return f"questions={len(self.questions)}"


def test_repl_runs_each_question_independently(tmp_path):
    orchestrator = FakeOrchestrator(tmp_path)
    input_stream = StringIO("first question\nsecond question\n/exit\n")
    output_stream = StringIO()

    run_repl(orchestrator, input_stream=input_stream, output_stream=output_stream)

    assert orchestrator.questions == ["first question", "second question"]
    assert orchestrator.states_are_distinct is True
    assert output_stream.getvalue().count("ANSWER") == 2


def test_trace_command_changes_console_detail(tmp_path):
    orchestrator = FakeOrchestrator(tmp_path)
    input_stream = StringIO("/trace full\n/last\n/exit\n")
    output_stream = StringIO()

    run_repl(orchestrator, input_stream=input_stream, output_stream=output_stream)

    assert orchestrator.trace.console_detail == "full"
    assert "questions=0" in output_stream.getvalue()


def test_repl_reports_when_json_trace_saving_is_disabled(tmp_path):
    orchestrator = FakeOrchestrator(tmp_path, save_trace=False)
    input_stream = StringIO("question\n/exit\n")
    output_stream = StringIO()

    run_repl(orchestrator, input_stream=input_stream, output_stream=output_stream)

    output = output_stream.getvalue()
    assert "TRACE NOT SAVED (disabled)" in output
    assert "TRACE SAVED None" not in output


def test_build_orchestrator_applies_trace_save_json(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli_module,
        "OpenAIChatModelClient",
        lambda _settings: object(),
    )
    config = AgentConfig(
        model=ModelSettings(
            model="test-model",
            base_url="https://model.example/v1",
            wire_api="chat_completions",
            reasoning_effort=None,
            store=False,
            api_key="test-key",
            tool_calling=True,
            vision=False,
        ),
        pageindex=PageIndexSettings(
            base_url="http://pageindex.test",
            timeout_seconds=30,
        ),
        runtime=RuntimeSettings(
            max_agent_actions=12,
            max_no_progress_actions=3,
            candidate_batch_size=5,
        ),
        trace=TraceSettings(
            console_detail="summary",
            save_json=False,
            output_dir=tmp_path / "traces",
        ),
    )

    _, trace = cli_module._build_orchestrator(config)

    assert trace.save_json is False

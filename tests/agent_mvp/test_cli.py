"""Tests for the terminal loop without network or model calls."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

from examples.react_agent.cli import run_repl
from examples.react_agent.contracts import FinalAnswer
from examples.react_agent.orchestrator import AgentRunResult
from examples.react_agent.state import AgentRunState


class FakeTrace:
    def __init__(self) -> None:
        self.console_detail = "summary"


class FakeOrchestrator:
    def __init__(self, tmp_path: Path) -> None:
        self.trace = FakeTrace()
        self.questions: list[str] = []
        self.states: list[AgentRunState] = []
        self._trace_path = tmp_path / "fake-run.json"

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

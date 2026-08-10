from __future__ import annotations

import pytest

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.prompts import RESEARCH_FUNCTION_PROMPT
from pageindex_agent.research.state import ResearchContractError

from conftest import FakeManagement, FakeResearch, ScriptedSession, make_repository, make_runtime, REVISION


def _request(question: str = "deadline") -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question=question,
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=12)],
    )


def test_native_function_loop_runs_ledger_research_observation_and_answer():
    session = ScriptedSession()
    result = ResearchTurnRunner(FakeResearch(), lambda: session, max_actions=6).run(_request())
    assert result.outcome == "answered"
    assert result.research_status == "complete"
    assert result.assistant_content == "The reporting deadline is 30 June. [cite_001]"
    assert session.closed


def test_application_reuses_native_runner_for_follow_up_history(tmp_path):
    repository = make_repository(tmp_path)
    sessions = []

    def factory():
        session = ScriptedSession()
        sessions.append(session)
        return session

    application = AgentApplicationService(
        repository,
        FakeManagement(),
        ResearchTurnRunner(FakeResearch(), factory, max_actions=6),
        make_runtime(),
    )
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    first = application.submit_turn(conversation.conversation_id, "first question")
    second = application.submit_turn(conversation.conversation_id, "follow up")
    assert first.outcome == "answered"
    assert second.outcome == "answered"
    assert len(sessions) == 2
    assert all(session.closed for session in sessions)
    repository.close()


def test_request_clarification_is_a_native_terminal_call():
    class ClarifyingSession:
        vision = False

        def configure_turn(self, request, context, *, tools=()):
            self.tools = tools

        def next_step(self, step_input):
            return ModelStep(
                status="completed",
                function_calls=(ModelFunctionCall(call_id="clarify_1", name="request_clarification", arguments={"question": "Which document do you mean?"}),),
            )

        def close(self):
            pass

    result = ResearchTurnRunner(FakeResearch(), ClarifyingSession).run(_request("Which one?"))
    assert result.outcome == "clarification_required"
    assert result.assistant_content == "Which document do you mean?"


def test_repeated_multi_call_argument_errors_are_bounded_without_spending_evidence_budget():
    class RepeatingInvalidSession:
        vision = False

        def __init__(self):
            self.step = 0
            self.requests = []
            self.closed = False

        def configure_turn(self, request, context, *, tools=()):
            self.tools = tools

        def next_step(self, step_input):
            self.requests.append(step_input)
            self.step += 1
            if self.step == 1:
                return ModelStep(
                    status="completed",
                    function_calls=(
                        ModelFunctionCall(
                            call_id="ledger_1",
                            name="manage_research_ledger",
                            arguments={
                                "objective": "create an evidence task",
                                "action": "create",
                                "new_items": [{"kind": "evidence_task", "text": "find evidence"}],
                                "updates": [],
                            },
                        ),
                    ),
                )
            if self.step <= 4:
                return ModelStep(
                    status="completed",
                    function_calls=tuple(
                        ModelFunctionCall(
                            call_id=f"read_{self.step}_{index}",
                            name="read_text",
                            arguments={"evidence_task_ids": ["et_001"]},
                        )
                        for index in range(3)
                    ),
                )
            raise AssertionError("the runner must stop after three correction attempts")

        def close(self):
            self.closed = True

    class Hooks:
        def __init__(self):
            self.context = None

        def commit_checkpoint(self, _boundary, context):
            self.context = context

    session = RepeatingInvalidSession()
    hooks = Hooks()
    with pytest.raises(ResearchContractError) as error:
        ResearchTurnRunner(FakeResearch(), lambda: session, max_actions=6).run(_request(), hooks=hooks)

    assert error.value.code == "invalid_model_output"
    assert error.value.retryable is True
    assert session.step == 4
    assert session.closed is True
    assert hooks.context is not None
    assert hooks.context.budget.evidence_actions_used == 0
    assert hooks.context.budget.no_progress_streak == 0


def test_overlong_objective_in_terminal_exclusivity_correction_does_not_crash():
    long_objective = "answer " + ("long " * 120)

    class OverlongObjectiveSession:
        vision = False

        def __init__(self):
            self.step = 0
            self.inputs = []

        def configure_turn(self, request, context, *, tools=()):
            pass

        def next_step(self, step_input):
            self.inputs.append(step_input)
            self.step += 1
            if self.step == 1:
                return ModelStep(
                    status="completed",
                    function_calls=(
                        ModelFunctionCall(
                            call_id="answer_1",
                            name="submit_answer",
                            arguments={
                                "answer_blocks": [{"text": "The answer is in the current text.", "source": "current_evidence", "evidence_ids": [], "history_message_ids": [], "history_citation_refs": []}],
                                "limitations": [],
                            },
                        ),
                        ModelFunctionCall(
                            call_id="ledger_1",
                            name="manage_research_ledger",
                            arguments={
                                "objective": long_objective,
                                "action": "create",
                                "new_items": [{"kind": "evidence_task", "text": "track the answer"}],
                                "updates": [],
                            },
                        ),
                    ),
                )
            raise AssertionError("the runner must stop after the first correction")

        def close(self):
            pass

    session = OverlongObjectiveSession()
    with pytest.raises(ResearchContractError) as error:
        ResearchTurnRunner(FakeResearch(), lambda: session, max_actions=6).run(_request())

    correction = session.inputs[1].tool_outputs[1].result
    assert correction["error"]["code"] == "terminal_call_must_be_exclusive"
    assert correction["status"] == "blocked"
    assert len(correction["objective"]) <= 240
    assert error.value.code == "invalid_model_output"


def test_prompt_keeps_pageindex_purpose_and_answer_sources_explicit():
    assert "The Ledger is optional" in RESEARCH_FUNCTION_PROMPT
    assert "Every PageIndex and visual-finding call" in RESEARCH_FUNCTION_PROMPT
    assert "model_judgment" in RESEARCH_FUNCTION_PROMPT
    assert "claim_type" not in RESEARCH_FUNCTION_PROMPT

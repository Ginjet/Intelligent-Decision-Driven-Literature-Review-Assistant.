from __future__ import annotations

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.prompts import RESEARCH_FUNCTION_PROMPT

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


def test_prompt_keeps_pageindex_purpose_and_answer_sources_explicit():
    assert "The Ledger is optional" in RESEARCH_FUNCTION_PROMPT
    assert "Every PageIndex and visual-finding call" in RESEARCH_FUNCTION_PROMPT
    assert "model_judgment" in RESEARCH_FUNCTION_PROMPT
    assert "claim_type" not in RESEARCH_FUNCTION_PROMPT

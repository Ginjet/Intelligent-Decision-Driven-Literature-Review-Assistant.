from __future__ import annotations

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import PublicFailure, TurnResult
from pageindex_agent.ports import ProgressEvent
from pageindex_agent.research.graph import ResearchTurnRunner

from conftest import FakeManagement, FakeResearch, ScriptedSession, make_repository, make_runtime


def test_submit_turn_persists_text_answer_and_evidence_citation(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    research = FakeResearch()
    sessions: list[ScriptedSession] = []

    def session_factory():
        session = ScriptedSession()
        sessions.append(session)
        return session

    runner = ResearchTurnRunner(research, session_factory, max_actions=6, max_no_progress_actions=2)
    application = AgentApplicationService(repository, management, runner, make_runtime())
    conversation = application.create_conversation("Deadline study")
    application.set_scope(conversation.conversation_id, ["doc_1"])
    progress = []

    result = application.submit_turn(conversation.conversation_id, "What is the reporting deadline?", progress.append)

    assert isinstance(result, TurnResult)
    assert result.outcome == "answered"
    assert result.citations[0].citation_id == "cite_001"
    assert result.citations[0].start_line == 2
    assert "[cite_001]" in result.assistant_content
    assert research.search_scopes == [["doc_1"]]
    assert progress[0].message == "正在判断下一项研究动作"
    search_action = next(event for event in progress if event.kind == "action" and event.tool_name == "search")
    assert search_action.objective == "find the deadline"
    assert search_action.message == "正在查找：find the deadline"
    read_evidence = next(event for event in progress if event.kind == "evidence" and event.tool_name == "read_text")
    assert read_evidence.observation_count == 1
    assert read_evidence.locator == {"documents": ["notes.md"], "lineRanges": [{"start": 2, "end": 4}], "sourceKinds": ["markdown_lines"]}
    assert any(event.kind == "evidence" for event in progress)
    turns, messages = application.history(conversation.conversation_id)
    assert [turn.status for turn in turns] == ["completed"]
    assert turns[0].progress_events[0].message == "正在判断下一项研究动作"
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[1].citations[0].availability == "current"
    assert sessions[0].closed
    repository.close()


def test_provider_failure_is_persisted_as_retryable_failure(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()

    class FailingRunner:
        def run(self, request, progress=None):
            if progress is not None:
                progress(ProgressEvent(kind="phase", message="正在连接模型服务"))
            error = RuntimeError("provider details must not be shown")
            error.code = "provider_unavailable"
            error.retryable = True
            error.public_message = "secret provider payload"
            raise error

    application = AgentApplicationService(repository, management, FailingRunner(), make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    result = application.submit_turn(conversation.conversation_id, "question")
    assert isinstance(result, PublicFailure)
    assert result.failure_code == "provider_unavailable"
    assert "secret" not in result.public_message
    turns, _messages = application.history(conversation.conversation_id)
    assert turns[0].status == "failed"
    assert turns[0].failure is not None and turns[0].failure.retryable
    assert [event.message for event in turns[0].progress_events] == ["正在连接模型服务"]
    repository.close()

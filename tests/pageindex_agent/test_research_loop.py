from __future__ import annotations

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import TurnResult
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.prompts import decision_prompt

from conftest import FakeManagement, FakeResearch, ScriptedSession, make_repository, make_runtime


def test_recent_context_contains_only_completed_turns(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    research = FakeResearch()
    sessions: list[ScriptedSession] = []

    def factory():
        session = ScriptedSession()
        sessions.append(session)
        return session

    runner = ResearchTurnRunner(research, factory, max_actions=6, max_no_progress_actions=2)
    application = AgentApplicationService(repository, management, runner, make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    assert isinstance(application.submit_turn(conversation.conversation_id, "first question"), TurnResult)
    assert isinstance(application.submit_turn(conversation.conversation_id, "follow up"), TurnResult)

    assert len(sessions[1].requests[0].recent_turns) == 1
    assert sessions[1].requests[0].recent_turns[0].user_content == "first question"
    repository.close()


def test_visual_plan_requires_visual_evidence_before_finalizing():
    request = type("Request", (), {"question": "What does the figure show?"})()

    prompt = decision_prompt(
        request,
        {
            "plan": {"visual_intent": True},
            "observations": [],
            "capabilities": {"vision_enabled": True},
        },
        must_finalize=False,
    )

    assert "vision=true" in prompt
    assert "must_finalize=false" in prompt
    assert "view_pages" not in prompt

    final_prompt = decision_prompt(
        request,
        {
            "plan": {"visual_intent": True},
            "observations": [{"source_kind": "rendered_page"}],
        },
        must_finalize=True,
    )
    assert "must_finalize=true" in final_prompt

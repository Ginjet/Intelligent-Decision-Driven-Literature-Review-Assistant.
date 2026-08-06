from __future__ import annotations

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import DocumentSummary, TurnRequest, TurnResult
from pageindex_agent.research.contracts import AnswerBlock, Decision, FinalAnswer, ToolCall
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.prompts import RESEARCH_DECISION_PROMPT, decision_prompt

from conftest import FakeManagement, FakeResearch, ScriptedSession, make_repository, make_runtime


def test_first_action_is_model_decision_and_recent_context_has_ids(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    research = FakeResearch()
    sessions: list[ScriptedSession] = []

    def factory():
        session = ScriptedSession()
        sessions.append(session)
        return session

    application = AgentApplicationService(
        repository,
        management,
        ResearchTurnRunner(research, factory, max_actions=6, max_no_progress_actions=2),
        make_runtime(),
    )
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    assert isinstance(application.submit_turn(conversation.conversation_id, "first question"), TurnResult)
    assert isinstance(application.submit_turn(conversation.conversation_id, "follow up"), TurnResult)

    assert sessions[0].requests[0][1]["research_state"]["observations"] == []
    request, context = sessions[1].requests[0]
    assert request.recent_turns[0].user_message_id
    assert request.recent_turns[0].assistant_message_id
    assert context["recent_context"]["turns"][0]["citation_locators"]
    assert "plan" not in context
    assert "candidate_pool" not in context
    repository.close()


def test_clarify_does_not_consume_tool_budget():
    class ClarifyingSession:
        vision = False

        def decide(self, request, context, *, tools=(), must_finalize=False):
            return Decision(action="clarify", clarification={"question": "Which document do you mean?"})

        def close(self):
            pass

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="Which document?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md")],
    )
    result = ResearchTurnRunner(FakeResearch(), ClarifyingSession, max_actions=1).run(request)
    assert result.outcome == "clarification_required"
    assert result.stop_reason == "clarification_required"


def test_multiple_independent_calls_are_serial_and_dependency_is_deferred():
    class Session:
        vision = False

        def __init__(self):
            self.step = 0

        def decide(self, request, context, *, tools=(), must_finalize=False):
            self.step += 1
            if self.step == 1:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger", name="manage_research_ledger", arguments={"objective": "track", "action": "create", "items": [{"item_id": "research_1", "kind": "research_item", "requirement": "find deadline", "source_text": None, "normalized_requirement": None, "research_question": "What is the deadline?", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []})])
            if self.step == 2:
                return Decision(
                    action="tool",
                    tool_calls=[
                        ToolCall(call_id="a", name="search", arguments={"objective": "find it", "query": "deadline"}),
                        ToolCall(call_id="b", name="read_text", arguments={"objective": "read it", "handles": ["h_001"]}),
                    ],
                )
            if self.step == 3:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="c", name="read_text", arguments={"objective": "read it", "handles": ["h_001"]})])
            if self.step == 4:
                observation = context["research_state"]["observations"][0]
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger_close", name="manage_research_ledger", arguments={"objective": "close", "action": "revise", "items": [{"item_id": "research_1", "kind": "research_item", "requirement": "find deadline", "source_text": None, "normalized_requirement": None, "research_question": "What is the deadline?", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [observation["observation_id"]], "missing": "", "completion_basis": "The text observation answers the question."}], "audit_events": [{"event_id": "close_2", "version": 2, "operation": "revise", "affected_item_ids": ["research_1"], "replacement_item_ids": [], "note": "close"}]} )])
            observation = context["research_state"]["observations"][0]
            return Decision(action="answer", final_answer=FinalAnswer(status="answered", research_status="complete", answer_blocks=[AnswerBlock(text="30 June", evidence_ids=[observation["observation_id"]])], research_item_dispositions=[{"item_id": "research_1", "disposition": "supported", "completion_basis": "The text observation answers the question.", "evidence_ids": [observation["observation_id"]], "missing": ""}]))

        def close(self):
            pass

    research = FakeResearch()
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="deadline",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md", line_count=12)],
    )
    result = ResearchTurnRunner(research, Session, max_actions=4, max_no_progress_actions=3).run(request)
    assert result.outcome == "answered"
    assert research.calls == ["search", "evidence_refs", "evidence_lines"]


def test_prompt_has_semantic_sections_and_no_planner_path():
    request = TurnRequest(turn_id="t", conversation_id="c", question="q", scope_doc_ids=["doc_1"])
    prompt = decision_prompt(request, {"recent_context": {}, "scope": {}, "research_state": {}, "capabilities": {}, "budget": {}}, must_finalize=False)
    assert '"raw_question": "q"' in prompt
    assert "research_state" in prompt
    assert "budget" in prompt
    assert "QueryPlan" not in RESEARCH_DECISION_PROMPT
    assert "hidden reasoning" in RESEARCH_DECISION_PROMPT


def test_history_recall_uses_message_source_without_new_pageindex_read(tmp_path):
    repository = make_repository(tmp_path)
    management = FakeManagement()
    research = FakeResearch()

    class FirstSession:
        vision = False

        def __init__(self):
            self.step = 0

        def decide(self, request, context, *, tools=(), must_finalize=False):
            self.step += 1
            if self.step == 1:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger", name="manage_research_ledger", arguments={"objective": "track", "action": "create", "items": [{"item_id": "history_item", "kind": "research_item", "requirement": "read deadline", "source_text": None, "normalized_requirement": None, "research_question": "What is the deadline?", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []})])
            if self.step == 2:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="read", name="read_text", arguments={"objective": "read the deadline", "doc_id": "doc_1", "start_line": 2, "end_line": 4})])
            if self.step == 3:
                observation = context["research_state"]["observations"][0]
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger_close", name="manage_research_ledger", arguments={"objective": "close", "action": "revise", "items": [{"item_id": "history_item", "kind": "research_item", "requirement": "read deadline", "source_text": None, "normalized_requirement": None, "research_question": "What is the deadline?", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [observation["observation_id"]], "missing": "", "completion_basis": "The deadline text was read."}], "audit_events": [{"event_id": "close_2", "version": 2, "operation": "revise", "affected_item_ids": ["history_item"], "replacement_item_ids": [], "note": "close"}]} )])
            observation = context["research_state"]["observations"][0]
            return Decision(action="answer", final_answer=FinalAnswer(status="answered", research_status="complete", answer_blocks=[AnswerBlock(text="30 June", evidence_ids=[observation["observation_id"]])], research_item_dispositions=[{"item_id": "history_item", "disposition": "supported", "completion_basis": "The deadline text was read.", "evidence_ids": [observation["observation_id"]], "missing": ""}]))

        def close(self):
            pass

    class RecallSession:
        vision = False

        def __init__(self):
            self.requests = []

        def decide(self, request, context, *, tools=(), must_finalize=False):
            self.requests.append(context)
            if len(self.requests) == 1:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger", name="manage_research_ledger", arguments={"objective": "track history", "action": "create", "items": [{"item_id": "history_recall", "kind": "user_constraint", "requirement": "recall the prior answer", "source_text": request.question, "normalized_requirement": "recall public history", "research_question": None, "evidence_requirement": None, "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [], "missing": "", "completion_basis": "The public history message answers the request."}], "audit_events": []})])
            message_id = context["recent_context"]["turns"][0]["assistant_message_id"]
            return Decision(action="answer", final_answer=FinalAnswer(status="answered", research_status="complete", answer_blocks=[AnswerBlock(text="上一轮回答是 30 June。", history_message_ids=[message_id], claim_type="history_recall")], research_item_dispositions=[{"item_id": "history_recall", "disposition": "supported", "completion_basis": "The public history message answers the request.", "evidence_ids": [], "missing": ""}]))

        def close(self):
            pass

    sessions = [FirstSession(), RecallSession()]
    application = AgentApplicationService(repository, management, ResearchTurnRunner(research, lambda: sessions.pop(0)), make_runtime())
    conversation = application.create_conversation()
    application.set_scope(conversation.conversation_id, ["doc_1"])
    first = application.submit_turn(conversation.conversation_id, "What is the deadline?")
    second = application.submit_turn(conversation.conversation_id, "What did you say last time?")
    assert isinstance(first, TurnResult)
    assert isinstance(second, TurnResult)
    assert second.citations == []
    assert second.outcome == "answered"
    assert research.calls == ["evidence_lines"]
    repository.close()


def test_new_document_fact_is_reread_even_when_revision_is_unchanged():
    research = FakeResearch()

    class ReReadSession:
        vision = False

        def __init__(self):
            self.step = 0

        def decide(self, request, context, *, tools=(), must_finalize=False):
            self.step += 1
            if self.step == 1:
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger", name="manage_research_ledger", arguments={"objective": "track", "action": "create", "items": [{"item_id": "reread_item", "kind": "research_item", "requirement": "read the fact", "source_text": None, "normalized_requirement": None, "research_question": "What is the fact?", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []})])
            if self.step == 2:
                return Decision(action="tool", tool_calls=[ToolCall(call_id=str(self.step), name="read_text", arguments={"objective": f"read fact {self.step}", "doc_id": "doc_1", "start_line": 2, "end_line": 4})])
            if self.step == 3:
                observation = context["research_state"]["observations"][0]
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger_close", name="manage_research_ledger", arguments={"objective": "close", "action": "revise", "items": [{"item_id": "reread_item", "kind": "research_item", "requirement": "read the fact", "source_text": None, "normalized_requirement": None, "research_question": "What is the fact?", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [observation["observation_id"]], "missing": "", "completion_basis": "The fact was reread."}], "audit_events": [{"event_id": "close_2", "version": 2, "operation": "revise", "affected_item_ids": ["reread_item"], "replacement_item_ids": [], "note": "close"}]} )])
            observation = context["research_state"]["observations"][0]
            return Decision(action="answer", final_answer=FinalAnswer(status="answered", research_status="complete", answer_blocks=[AnswerBlock(text="30 June", evidence_ids=[observation["observation_id"]])], research_item_dispositions=[{"item_id": "reread_item", "disposition": "supported", "completion_basis": "The fact was reread.", "evidence_ids": [observation["observation_id"]], "missing": ""}]))

        def close(self):
            pass

    sessions = [ReReadSession(), ReReadSession()]
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="deadline",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md", line_count=12)],
    )
    runner = ResearchTurnRunner(research, lambda: sessions.pop(0), max_actions=5)
    assert runner.run(request).outcome == "answered"
    request = request.model_copy(update={"turn_id": "turn_2", "question": "another fact"})
    assert runner.run(request).outcome == "answered"
    assert research.calls == ["evidence_lines", "evidence_lines"]


def test_no_progress_hard_limit_forces_insufficient_evidence():
    class StuckSession:
        vision = False

        def decide(self, request, context, *, tools=(), must_finalize=False):
            if must_finalize and not getattr(self, "closed", False):
                self.closed = True
                return Decision(action="tool", tool_calls=[ToolCall(call_id="close", name="manage_research_ledger", arguments={"objective": "close the blocked item", "action": "revise", "items": [{"item_id": "blocked_item", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "terminal", "disposition": "insufficient", "evidence_ids": [], "missing": "The research boundary was reached without evidence.", "completion_basis": "The no-progress boundary was reached."}], "audit_events": [{"event_id": "close_2", "version": 2, "operation": "revise", "affected_item_ids": ["blocked_item"], "replacement_item_ids": [], "note": "close"}]} )])
            if must_finalize:
                return Decision(action="answer", final_answer=FinalAnswer(status="insufficient_evidence", research_status="insufficient", answer_blocks=[], research_item_dispositions=[{"item_id": "blocked_item", "disposition": "insufficient", "completion_basis": "The no-progress boundary was reached.", "evidence_ids": [], "missing": "The research boundary was reached without evidence."}], limitations=["no progress"], missing_aspects=["answer evidence"]))
            if not getattr(self, "started", False):
                self.started = True
                return Decision(action="tool", tool_calls=[ToolCall(call_id="ledger", name="manage_research_ledger", arguments={"objective": "track", "action": "create", "items": [{"item_id": "blocked_item", "kind": "research_item", "requirement": "answer q", "source_text": None, "normalized_requirement": None, "research_question": "Answer q", "evidence_requirement": "text", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []})])
            return Decision(action="tool", tool_calls=[ToolCall(call_id="same", name="unknown", arguments={"objective": "make no progress"})])

        def close(self):
            pass

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="q",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md")],
    )
    result = ResearchTurnRunner(FakeResearch(), StuckSession, max_actions=10, max_no_progress_actions=2).run(request)
    assert result.outcome == "insufficient_evidence"
    assert result.stop_reason == "no_progress_limit"

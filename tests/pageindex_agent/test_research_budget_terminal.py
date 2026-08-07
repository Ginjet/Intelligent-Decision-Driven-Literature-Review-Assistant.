from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.openai_transport import OpenAITransport, ProviderError
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import BudgetState, ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_budget",
        conversation_id="conv_budget",
        question="What is the answer?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="notes.md", line_count=12)],
    )


def _item(*, lifecycle="pending", disposition=None, evidence_ids=None, missing="", completion_basis=""):
    return {
        "item_id": "answer_item",
        "kind": "research_item",
        "requirement": "answer the question",
        "source_text": None,
        "normalized_requirement": None,
        "research_question": "What is the answer?",
        "evidence_requirement": "current text",
        "lifecycle": lifecycle,
        "disposition": disposition,
        "evidence_ids": evidence_ids or [],
        "missing": missing,
        "completion_basis": completion_basis,
    }


def _ledger_call(call_id, action, item, version=1):
    return {
        "call_id": call_id,
        "name": "manage_research_ledger",
        "arguments": {
            "objective": "maintain the research ledger",
            "action": action,
            "items": [item],
            "audit_events": [] if version == 1 else [{"event_id": f"ledger_{version}", "version": version, "operation": "revise", "affected_item_ids": ["answer_item"], "replacement_item_ids": [], "note": "update"}],
        },
    }


def _model_step(call):
    return ModelStep(status="completed", function_calls=(ModelFunctionCall.model_validate(call),))


class BudgetClosureNativeSession:
    vision = False

    def __init__(self):
        self.step = 0
        self.inputs = []

    def configure_turn(self, request, context, *, tools=()):
        self.tools = tools

    def next_step(self, step_input):
        self.inputs.append(step_input)
        self.step += 1
        if self.step == 1:
            return _model_step(_ledger_call("ledger_1", "create", _item()))
        if self.step == 2:
            return _model_step({"call_id": "read_1", "name": "read_text", "arguments": {"objective": "read answer", "doc_id": "doc_1", "document_revision": REVISION, "start_line": 2, "end_line": 4, "research_item_ids": ["answer_item"]}})
        observation_id = next(output.result["observations"][0]["observation_id"] for input_item in reversed(self.inputs) for output in input_item.tool_outputs if output.result.get("observations"))
        if self.step == 3:
            return _model_step(_ledger_call("ledger_2", "revise", _item(lifecycle="terminal", disposition="supported", evidence_ids=[observation_id], completion_basis="The text observation answers the question."), version=2))
        return _model_step({"call_id": "answer_1", "name": "submit_answer", "arguments": {"research_status": "complete", "answer_blocks": [{"text": "The answer is in the current text.", "evidence_ids": [observation_id], "history_message_ids": [], "claim_type": "direct"}], "research_item_dispositions": [{"item_id": "answer_item", "disposition": "supported", "completion_basis": "The text observation answers the question.", "evidence_ids": [observation_id], "missing": ""}], "limitations": [], "missing_aspects": []}})

    def close(self):
        pass


def test_budget_matrix_has_one_evidence_counter_and_stable_retry_keys():
    budget = BudgetState(max_evidence_actions=2, max_no_progress=3)
    assert budget.try_consume("inspect", "inspect-1")
    assert budget.try_consume("manage_research_ledger", "ledger-1")
    assert budget.evidence_actions_used == 0
    assert budget.try_consume("search", "search-1")
    assert budget.try_consume("search", "search-1")
    assert budget.evidence_actions_used == 1
    assert budget.try_consume("view_page", "view-2")
    assert budget.evidence_actions_used == 2
    assert not budget.try_consume("read_text", "read-3")
    assert budget.context() == {"evidence_actions_remaining": 0, "no_progress_streak": 0, "max_no_progress": 3, "stop_reason": "budget_exhausted"}


def test_logical_operation_key_changes_with_query_and_locator():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, vision=True)
    first = tools.logical_operation_key("read_text", {"doc_id": "doc_1", "start_line": 1, "end_line": 2})
    second = tools.logical_operation_key("read_text", {"doc_id": "doc_1", "start_line": 2, "end_line": 3})
    assert first and second and first != second


def test_budget_exhaustion_still_allows_ledger_revision_and_submission():
    session = BudgetClosureNativeSession()
    result = ResearchTurnRunner(FakeResearch(), lambda: session, max_actions=1).run(_request())
    assert result.outcome == "answered"
    assert session.inputs[2].must_finalize is True
    assert session.inputs[2].operation == "finalization"


class TerminalRepairNativeSession:
    vision = False

    def __init__(self, mode="repair"):
        self.step = 0
        self.mode = mode
        self.inputs = []

    def configure_turn(self, request, context, *, tools=()):
        self.tools = tools

    def next_step(self, step_input):
        self.inputs.append(step_input)
        self.step += 1
        if self.step == 1:
            return _model_step(_ledger_call("ledger_1", "create", _item()))
        if self.mode in {"repair", "clarification"} and self.step == 2:
            return _model_step({"call_id": "submit_open", "name": "submit_answer", "arguments": {"research_status": "insufficient", "answer_blocks": [], "research_item_dispositions": [{"item_id": "answer_item", "disposition": "insufficient", "completion_basis": "premature", "evidence_ids": [], "missing": "not researched"}], "limitations": ["not researched"], "missing_aspects": ["current text"]}})
        if self.mode == "repair" and self.step == 3:
            return _model_step({"call_id": "read_1", "name": "read_text", "arguments": {"objective": "read answer", "doc_id": "doc_1", "document_revision": REVISION, "start_line": 2, "end_line": 4, "research_item_ids": ["answer_item"]}})
        if self.mode == "repair" and self.step == 4:
            observation_id = next(output.result["observations"][0]["observation_id"] for input_item in reversed(self.inputs) for output in input_item.tool_outputs if output.result.get("observations"))
            item = _item(lifecycle="terminal", disposition="supported", evidence_ids=[observation_id], completion_basis="The observation answers the question.")
            return _model_step(_ledger_call("ledger_2", "revise", item, version=2))
        if self.mode == "clarification":
            return _model_step({"call_id": f"clarify_{self.step}", "name": "request_clarification", "arguments": {"question": "clarify"}})
        observation_id = next(output.result["observations"][0]["observation_id"] for input_item in reversed(self.inputs) for output in input_item.tool_outputs if output.result.get("observations"))
        return _model_step({"call_id": "answer_1", "name": "submit_answer", "arguments": {"research_status": "complete", "answer_blocks": [{"text": "The answer is supported.", "evidence_ids": [observation_id], "history_message_ids": [], "claim_type": "direct"}], "research_item_dispositions": [{"item_id": "answer_item", "disposition": "supported", "completion_basis": "The observation answers the question.", "evidence_ids": [observation_id], "missing": ""}], "limitations": [], "missing_aspects": []}})

    def close(self):
        pass


def test_open_item_submission_returns_structured_error_then_repairs():
    session = TerminalRepairNativeSession()
    result = ResearchTurnRunner(FakeResearch(), lambda: session).run(_request())
    assert result.outcome == "answered"
    rejected = session.inputs[2].tool_outputs[0].result["error"]
    assert rejected["code"] == "item_still_open"
    assert rejected["details"]["attempt"] == 1
    assert rejected["details"]["max_attempts"] == 2
    assert rejected["details"]["stage"] == "terminal_validation"
    assert rejected["details"]["errors"] == [
        {
            "type": "item_still_open",
            "path": [],
            "message": "Every Research Ledger item must be terminal before submission.",
        }
    ]


def test_terminal_schema_error_returns_every_safe_pydantic_issue():
    class InvalidTerminalSession(TerminalRepairNativeSession):
        def next_step(self, step_input):
            self.inputs.append(step_input)
            self.step += 1
            if self.step == 1:
                return _model_step(_ledger_call("ledger_1", "create", _item()))
            return _model_step(
                {
                    "call_id": f"invalid_{self.step}",
                    "name": "submit_answer",
                    "arguments": {
                        "research_status": 7,
                        "answer_blocks": "not-an-array",
                        "unexpected": "must-not-be-echoed",
                    },
                }
            )

    session = InvalidTerminalSession()
    with pytest.raises(ResearchContractError, match="repair attempts"):
        ResearchTurnRunner(FakeResearch(), lambda: session).run(_request())
    error = session.inputs[2].tool_outputs[0].result["error"]
    assert error["code"] == "invalid_terminal_submission"
    assert error["message"] == "Terminal submission does not match the required schema."
    assert error["details"]["stage"] == "terminal_schema"
    assert len(error["details"]["errors"]) >= 5
    assert "'input':" not in str(error["details"])
    assert "must-not-be-echoed" not in str(error["details"])


def test_clarification_after_terminal_failure_is_not_user_clarification():
    session = TerminalRepairNativeSession(mode="clarification")
    with pytest.raises(ResearchContractError, match="repair attempts") as error:
        ResearchTurnRunner(FakeResearch(), lambda: session).run(_request())
    assert error.value.code == "invalid_terminal_submission"


def test_provider_transport_uses_five_retries_and_fixed_backoff(monkeypatch):
    attempts = []
    waits = []

    class Responses:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if len(attempts) <= 5:
                raise ProviderError("temporary", retryable=True)
            return SimpleNamespace(output_text='{"ok":true}', output=[], usage=None, id="resp_1")

    from pageindex_agent.infrastructure import openai_transport

    monkeypatch.setattr(openai_transport.time, "sleep", waits.append)
    transport = OpenAITransport(ModelProfile(model="test"), "key", client=SimpleNamespace(responses=Responses()))
    callbacks = []
    reply = transport.complete(system_prompt="s", user_prompt="u", schema_name="x", schema={"type": "object"}, retry_callback=lambda *value: callbacks.append(value))
    assert reply.parsed == {"ok": True}
    assert len(attempts) == 6
    assert waits == [1, 2, 4, 8, 16]
    assert callbacks == [(1, 5, "transient"), (2, 5, "transient"), (3, 5, "transient"), (4, 5, "transient"), (5, 5, "transient")]


def test_provider_protocol_error_is_not_retried():
    attempts = []

    class Responses:
        def create(self, **kwargs):
            attempts.append(kwargs)
            raise ProviderError("schema rejected", retryable=False)

    transport = OpenAITransport(ModelProfile(model="test"), "key", client=SimpleNamespace(responses=Responses()))
    with pytest.raises(ProviderError):
        transport.complete(system_prompt="s", user_prompt="u", schema_name="x", schema={"type": "object"})
    assert len(attempts) == 1

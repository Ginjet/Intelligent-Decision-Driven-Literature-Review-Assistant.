from types import SimpleNamespace

import pytest

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.openai_transport import OpenAITransport, ProviderError
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep, ModelUsage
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


def _step(call, *, usage=None):
    return ModelStep(status="completed", function_calls=(ModelFunctionCall.model_validate(call),), usage=usage or ModelUsage())


class BudgetClosureSession:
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
            return _step({"call_id": "ledger_1", "name": "manage_research_ledger", "arguments": {"objective": "track", "action": "create", "new_items": [{"kind": "evidence_task", "text": "find answer"}], "updates": []}})
        if self.step == 2:
            return _step({"call_id": "read_1", "name": "read_text", "arguments": {"objective": "read answer", "doc_id": "doc_1", "start_line": 2, "end_line": 4, "evidence_task_ids": ["et_001"]}})
        observation_id = next(output.result["observations"][0]["observation_id"] for request in reversed(self.inputs) for output in request.tool_outputs if output.result.get("observations"))
        if self.step == 3:
            return _step({"call_id": "ledger_2", "name": "manage_research_ledger", "arguments": {"objective": "close", "action": "update", "new_items": [], "updates": [{"item_id": "et_001", "status": "supported", "resolution": "The text answers the question.", "reason": "", "evidence_ids": [observation_id], "history_citation_refs": []}]}})
        return _step({"call_id": "answer_1", "name": "submit_answer", "arguments": {"answer_blocks": [{"text": "The answer is in the current text.", "source": "current_evidence", "evidence_ids": [observation_id], "history_message_ids": [], "history_citation_refs": []}], "limitations": []}})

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
    assert budget.context()["stop_reason"] == "budget_exhausted"


def test_logical_operation_key_changes_with_query_and_locator():
    context = ResearchContext.create(_request())
    tools = ResearchTools(FakeResearch(), context, vision=True)
    first = tools.logical_operation_key("read_text", {"doc_id": "doc_1", "start_line": 1, "end_line": 2})
    second = tools.logical_operation_key("read_text", {"doc_id": "doc_1", "start_line": 2, "end_line": 3})
    assert first and second and first != second


def test_budget_exhaustion_still_allows_ledger_closure_and_submission():
    session = BudgetClosureSession()
    result = ResearchTurnRunner(FakeResearch(), lambda: session, max_actions=1).run(_request())
    assert result.outcome == "answered"
    assert session.inputs[2].must_finalize is True
    assert session.inputs[2].operation == "finalization"


def test_terminal_schema_failure_is_bounded_and_structured():
    class InvalidSession:
        vision = False

        def __init__(self):
            self.step = 0
            self.inputs = []

        def configure_turn(self, request, context, *, tools=()):
            pass

        def next_step(self, step_input):
            self.inputs.append(step_input)
            self.step += 1
            return _step({"call_id": f"invalid_{self.step}", "name": "submit_answer", "arguments": {"answer_blocks": "bad", "unexpected": "secret"}})

        def close(self):
            pass

    session = InvalidSession()
    with pytest.raises(ResearchContractError) as error:
        ResearchTurnRunner(FakeResearch(), lambda: session).run(_request())
    assert error.value.code == "terminal_submission_exhausted"
    assert len(error.value.attempts) == 3
    assert all(attempt["issues"] for attempt in error.value.attempts)
    assert "secret" not in str(error.value.attempts)
    first_rejection = session.inputs[1].tool_outputs[0].result["error"]
    assert first_rejection["retryable"] is True
    assert first_rejection["details"]["max_attempts"] == 3
    assert first_rejection["details"]["allowed_fields"] == [
        "answer_blocks",
        "limitations",
    ]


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
    reply = transport.complete(system_prompt="s", user_prompt="u", schema_name="x", schema={"type": "object"})
    assert reply.parsed == {"ok": True}
    assert len(attempts) == 6
    assert waits == [1, 2, 4, 8, 16]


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

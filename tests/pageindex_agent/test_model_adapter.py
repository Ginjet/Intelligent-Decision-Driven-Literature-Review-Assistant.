from types import SimpleNamespace

from pageindex_agent.config import ModelProfile
from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.infrastructure.model_adapter import ModelAdapter, ModelTurnSession
from pageindex_agent.infrastructure.openai_transport import ProviderReply
from pageindex_agent.model_contracts import ModelStepInput


def _request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conversation_1",
        question="Find the deadline.",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision="sha256:" + "a" * 64, document_type="md", doc_name="notes.md")],
    )


def test_native_session_parses_provider_tool_calls_and_replays_outputs():
    class Transport:
        def __init__(self):
            self.calls = []

        def responses_step(self, **kwargs):
            self.calls.append(kwargs)
            return ProviderReply(
                tool_calls=[{"call_id": "call_1", "name": "functions.search", "arguments": {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "reporting deadline"}}],
                usage={},
                output_items=[{"type": "function_call", "call_id": "call_1"}],
            )

    transport = Transport()
    session = ModelTurnSession(transport, ModelProfile(model="gpt-test"))
    session.configure_turn(_request(), {}, tools=[{"name": "search"}])
    step = session.next_step(ModelStepInput())
    assert step.function_calls[0].name == "search"
    assert step.function_calls[0].arguments["objective"] == "find deadline"

    output = {"status": "progress", "objective": "find deadline"}
    session.next_step(ModelStepInput(tool_outputs=[{"call_id": "call_1", "name": "search", "result": output}]))
    assert transport.calls[-1]["step_input"].tool_outputs[0].call_id == "call_1"


def test_native_session_rejects_unknown_tool_output_call_ids():
    class Transport:
        def responses_step(self, **kwargs):
            return ProviderReply(tool_calls=[], usage={})

    session = ModelTurnSession(Transport(), ModelProfile(model="gpt-test"))
    session.configure_turn(_request(), {}, tools=[])
    try:
        session.next_step(ModelStepInput(tool_outputs=[{"call_id": "unknown", "name": "search", "result": {"status": "blocked"}}]))
    except RuntimeError as error:
        assert getattr(error, "code", None) == "invalid_model_output"
    else:
        raise AssertionError("unknown call IDs must be rejected")


def test_attachment_lifecycle_is_turn_local():
    session = ModelTurnSession(SimpleNamespace(responses_step=lambda **kwargs: ProviderReply()), ModelProfile(model="gpt-test", vision=True))
    session.add_attachment("att_1", "image/png", "iVBORw0KGgo=")
    assert session.attachments_for(["att_1"])[0]["media_type"] == "image/png"
    session.close()
    assert session.attachments_for(["att_1"]) == []


def test_model_adapter_forwards_retry_policy():
    adapter = ModelAdapter(ModelProfile(model="gpt-test"), "key", timeout_seconds=45, retry_attempts=2, retry_backoff_seconds=0.25)
    assert adapter.transport.retry_attempts == 2
    assert adapter.transport.retry_backoff_seconds == 0.25

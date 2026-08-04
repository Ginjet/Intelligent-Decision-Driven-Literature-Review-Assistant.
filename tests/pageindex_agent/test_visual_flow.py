from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest, TurnResult
from pageindex_agent.research.contracts import AnswerBlock, Decision, FinalAnswer
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


class VisualSession:
    vision = True

    def __init__(self):
        self.step = 0
        self.attachments = {}
        self.saw_attachment = False
        self.closed = False

    def decide(self, request, context, *, tools=(), must_finalize=False):
        self.step += 1
        if self.step == 1:
            return Decision(
                action="tool",
                tool_calls=[
                    {
                        "call_id": "view",
                        "name": "view_page",
                        "arguments": {"objective": "inspect the framework figure", "doc_id": "doc_1", "physical_page": 2},
                    }
                ],
            )
        observation = context["research_state"]["observations"][0]
        self.saw_attachment = bool(self.attachments)
        return Decision(action="answer", final_answer=FinalAnswer(status="answered", answer_blocks=[AnswerBlock(text="The figure is on page two.", evidence_ids=[observation["observation_id"]])]))

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def close(self):
        self.closed = True
        self.attachments.clear()


def test_natural_page_read_is_direct_visual_evidence_and_bytes_are_ephemeral():
    research = FakeResearch()
    session = VisualSession()
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is on page 2?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="report.pdf", page_count=4)],
    )
    result = ResearchTurnRunner(research, lambda: session, max_actions=3, max_visual_actions=2).run(request)
    assert isinstance(result, TurnResult)
    assert result.outcome == "answered"
    assert result.citations[0].source_kind == "rendered_page"
    assert result.citations[0].physical_page == 2
    assert session.saw_attachment
    assert session.closed
    assert "data_base64" not in result.model_dump_json()
    assert "iVBORw0KGgo" not in result.model_dump_json()
    assert research.calls == ["rendered_pages"]


def test_multi_document_natural_page_requires_document_disambiguation():
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="page 2",
        scope_doc_ids=["doc_1", "doc_2"],
        documents=[
            DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="a.pdf", page_count=3),
            DocumentSummary(doc_id="doc_2", document_revision=REVISION, document_type="pdf", doc_name="b.pdf", page_count=3),
        ],
    )
    context = ResearchContext.create(request)
    result = ResearchTools(FakeResearch(), context, vision=True).execute("view_page", {"objective": "view page two", "physical_page": 2})
    assert result["status"] == "blocked"
    assert result["error"]["code"] == "document_ambiguous"


def test_visual_budget_is_independent_from_total_budget():
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="page 2",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="a.pdf", page_count=3)],
    )
    context = ResearchContext.create(request)
    context.budget.max_vision_calls = 0
    tools = ResearchTools(FakeResearch(), context, vision=True)
    # The execution gate lives in Graph; direct tool execution still has a
    # uniform capability result and does not make a PageIndex call in Graph.
    result = tools.execute("view_page", {"objective": "view page two", "physical_page": 2})
    assert result["status"] == "progress"


def test_descriptor_page_field_creates_page_and_asset_handles():
    class VisualResearch(FakeResearch):
        def node_descriptors(self, refs):
            return [
                {
                    "doc_id": "doc_1",
                    "node_id": ref["node_id"],
                    "document_revision": REVISION,
                    "summary": "Figure",
                    "visual_items": [{"visual_id": "v1", "page": 2, "asset_id": "asset-1"}],
                }
                for ref in refs
            ]

    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="figure",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="a.pdf", page_count=3)],
    )
    context = ResearchContext.create(request)
    tools = ResearchTools(VisualResearch(), context, vision=True)
    inspected = tools.execute("inspect", {"objective": "inspect figure", "doc_id": "doc_1", "node_id": "0001"})

    assert {item["kind"] for item in inspected["handles"]} >= {"node", "page", "asset"}
    page = next(item for item in inspected["handles"] if item["kind"] == "page")
    viewed = tools.execute("view_page", {"objective": "view figure page", "handles": [page["handle"]]})
    assert viewed["observations"][0]["source_kind"] == "rendered_page"

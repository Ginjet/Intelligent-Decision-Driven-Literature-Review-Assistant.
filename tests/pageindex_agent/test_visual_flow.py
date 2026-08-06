from __future__ import annotations

import base64

import pymupdf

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
            return Decision(action="tool", tool_calls=[{
                "call_id": "ledger",
                "name": "manage_research_ledger",
                "arguments": {"objective": "track visual answer", "action": "create", "items": [{"item_id": "visual_item", "kind": "research_item", "requirement": "describe page 2", "source_text": None, "normalized_requirement": None, "research_question": "What is on page 2?", "evidence_requirement": "visual finding", "lifecycle": "pending", "disposition": None, "evidence_ids": [], "missing": "", "completion_basis": ""}], "audit_events": []},
            }])
        if self.step == 2:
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
        if self.step == 3:
            source = context["research_state"]["observations"][0]
            return Decision(action="tool", tool_calls=[{
                "call_id": "finding",
                "name": "record_visual_findings",
                "arguments": {"objective": "record visual finding", "source_observation_id": source["observation_id"], "findings": [{"finding_type": "description", "text": "A framework figure is on page two.", "location_hint": "center"}]},
            }])
        if self.step == 4:
            finding = context["research_state"]["observations"][1]
            return Decision(action="tool", tool_calls=[{
                "call_id": "ledger_close",
                "name": "manage_research_ledger",
                "arguments": {"objective": "close visual answer", "action": "revise", "items": [{"item_id": "visual_item", "kind": "research_item", "requirement": "describe page 2", "source_text": None, "normalized_requirement": None, "research_question": "What is on page 2?", "evidence_requirement": "visual finding", "lifecycle": "terminal", "disposition": "supported", "evidence_ids": [finding["observation_id"]], "missing": "", "completion_basis": "The page was viewed and a visual finding was recorded."}], "audit_events": [{"event_id": "close_2", "version": 2, "operation": "revise", "affected_item_ids": ["visual_item"], "replacement_item_ids": [], "note": "close"}]},
            }])
        finding = context["research_state"]["observations"][1]
        self.saw_attachment = bool(self.attachments)
        return Decision(action="answer", final_answer=FinalAnswer(status="answered", research_status="complete", answer_blocks=[AnswerBlock(text="The framework figure is on page two and shows the system boundary, control flow, and safety checks.", evidence_ids=[finding["observation_id"]])], research_item_dispositions=[{"item_id": "visual_item", "disposition": "supported", "completion_basis": "The page was viewed and a visual finding was recorded.", "evidence_ids": [finding["observation_id"]], "missing": ""}]))

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def close(self):
        self.closed = True
        self.attachments.clear()


def _asil_fixture() -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 100), "ASIL cover page")
    page = document.new_page()
    page.insert_text((72, 100), "Fig. 1 ASIL framework")
    page.insert_text((72, 130), "System boundary -> control flow -> safety checks")
    data = document.tobytes()
    document.close()
    return data


class ASILResearch(FakeResearch):
    def __init__(self, pdf_bytes: bytes):
        super().__init__()
        self.pdf_bytes = pdf_bytes

    def rendered_pages(self, refs):
        self.calls.append("rendered_pages")
        document = pymupdf.open(stream=self.pdf_bytes, filetype="pdf")
        try:
            values = []
            for ref in refs:
                page = document.load_page(int(ref["physical_page"]) - 1)
                values.append({"page_ref": dict(ref), "render_profile": "png@200dpi", "media_type": "image/png", "data_base64": base64.b64encode(page.get_pixmap().tobytes("png")).decode("ascii")})
            return values
        finally:
            document.close()


def test_natural_page_read_is_direct_visual_evidence_and_bytes_are_ephemeral(tmp_path):
    pdf_bytes = _asil_fixture()
    fixture = tmp_path / "asil-fixture.pdf"
    fixture.write_bytes(pdf_bytes)
    pdf_bytes = fixture.read_bytes()
    document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    assert len(document) == 2
    assert "Fig. 1 ASIL framework" in document.load_page(1).get_text()
    document.close()
    research = ASILResearch(pdf_bytes)
    session = VisualSession()
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is on page 2?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="asil-fixture.pdf", page_count=2)],
    )
    result = ResearchTurnRunner(research, lambda: session, max_actions=6, max_visual_actions=2).run(request)
    assert isinstance(result, TurnResult)
    assert result.outcome == "answered"
    assert result.citations[0].source_kind == "rendered_page"
    assert result.citations[0].physical_page == 2
    assert session.saw_attachment
    assert session.closed
    assert "data_base64" not in result.model_dump_json()
    assert "iVBORw0KGgo" not in result.model_dump_json()
    assert research.calls == ["rendered_pages"]


def test_asil_visual_flow_closes_after_evidence_budget_exhaustion():
    research = ASILResearch(_asil_fixture())
    session = VisualSession()
    request = TurnRequest(
        turn_id="turn_asil_budget",
        conversation_id="conv_asil_budget",
        question="What does Fig. 1 show?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="asil-fixture.pdf", page_count=2)],
    )
    result = ResearchTurnRunner(research, lambda: session, max_actions=1).run(request)
    assert result.outcome == "answered"
    assert result.citations[0].physical_page == 2
    assert "system boundary" in result.assistant_content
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

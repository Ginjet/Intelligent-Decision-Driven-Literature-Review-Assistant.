from __future__ import annotations

import base64

import pymupdf

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.model_contracts import ModelFunctionCall, ModelStep
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _pdf_fixture() -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 100), "cover page")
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


class VisualSession:
    vision = True

    def __init__(self):
        self.step = 0
        self.saw_attachment = False
        self.closed = False
        self.inputs = []

    def configure_turn(self, request, context, *, tools=()):
        self.tools = tools

    @staticmethod
    def _step(call):
        return ModelStep(status="completed", function_calls=(ModelFunctionCall.model_validate(call),))

    def next_step(self, step_input):
        self.inputs.append(step_input)
        self.step += 1
        self.saw_attachment = self.saw_attachment or bool(step_input.temporary_images)
        if self.step == 1:
            return self._step({"call_id": "ledger_1", "name": "manage_research_ledger", "arguments": {"objective": "track visual answer", "action": "create", "new_items": [{"kind": "evidence_task", "text": "describe page 2"}], "updates": []}})
        if self.step == 2:
            return self._step({"call_id": "view_1", "name": "view_page", "arguments": {"objective": "inspect the framework figure", "doc_id": "doc_1", "physical_page": 2, "evidence_task_ids": ["et_001"]}})
        if self.step == 3:
            source_id = next(output.result["observations"][0]["observation_id"] for output in step_input.tool_outputs if output.result.get("observations"))
            return self._step({"call_id": "finding_1", "name": "record_visual_findings", "arguments": {"objective": "record visual finding", "source_observation_id": source_id, "findings": [{"finding_type": "description", "text": "The page shows the system boundary and control flow.", "location_hint": "center"}], "evidence_task_ids": ["et_001"]}})
        if self.step == 4:
            observations = [event for request in self.inputs for event in request.tool_outputs if event.result.get("observations")]
            if not observations:
                raise AssertionError("visual finding output was not returned")
            finding_id = observations[-1].result["observations"][0]["observation_id"]
            return self._step({"call_id": "ledger_2", "name": "manage_research_ledger", "arguments": {"objective": "close visual answer", "action": "update", "new_items": [], "updates": [{"item_id": "et_001", "status": "supported", "resolution": "The finding describes the figure.", "reason": "", "evidence_ids": [finding_id], "history_citation_refs": []}]}})
        observations = [event for request in self.inputs for event in request.tool_outputs if event.result.get("observations")]
        finding_id = observations[-1].result["observations"][0]["observation_id"]
        return self._step({"call_id": "answer_1", "name": "submit_answer", "arguments": {"answer_blocks": [{"text": "The figure shows the system boundary and control flow.", "source": "current_evidence", "evidence_ids": [finding_id], "history_message_ids": [], "history_citation_refs": []}], "limitations": []}})

    def close(self):
        self.closed = True


def test_visual_sources_become_citable_only_after_findings():
    pdf_bytes = _pdf_fixture()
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
    assert result.outcome == "answered"
    assert result.citations[0].source_kind == "rendered_page"
    assert result.citations[0].physical_page == 2
    assert session.saw_attachment
    assert session.closed
    assert "data_base64" not in result.model_dump_json()
    assert research.calls == ["rendered_pages"]


def test_visual_tool_requires_an_open_evidence_task():
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="page 2",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="a.pdf", page_count=3)],
    )
    context = ResearchContext.create(request)
    result = ResearchTools(FakeResearch(), context, vision=True).execute("view_page", {"objective": "view page two", "physical_page": 2, "doc_id": "doc_1"})
    assert result["status"] == "blocked"
    assert result["error"]["code"] == "evidence_task_required"

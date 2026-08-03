from __future__ import annotations

from pageindex_agent.domain import DocumentSummary, TurnRequest, TurnResult
from pageindex_agent.research.contracts import AnswerBlock, Decision, FinalAnswer, QueryPlan, ToolCall
from pageindex_agent.research.graph import ResearchTurnRunner
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


class VisualResearch(FakeResearch):
    def evidence_refs(self, node_refs):
        return [{"doc_id": "doc_1", "node_id": "0001", "document_revision": REVISION, "page_refs": [{"doc_id": "doc_1", "document_revision": REVISION, "physical_page": 1}], "extracted_asset_refs": []} for _ in node_refs]

    def parsed_pages(self, refs, include=("text", "blocks", "assets")):
        return [{"page_ref": dict(refs[0]), "text": "A chart is on this page.", "blocks": [], "asset_refs": []}]

    def rendered_pages(self, refs):
        return [{"page_ref": dict(refs[0]), "render_profile": "png@200dpi", "media_type": "image/png", "data_base64": "iVBORw0KGgo="} for _ in refs]


class VisualSession:
    vision = True

    def __init__(self):
        self.step = 0
        self.attachments = {}
        self.saw_attachment = False
        self.closed = False

    def plan_or_clarify(self, request):
        return QueryPlan(standalone_query=request.question, required_aspects=["chart"], visual_intent=False)

    def decide(self, request, context, *, must_finalize=False):
        self.step += 1
        if self.step == 1:
            return Decision(action="tool", tool_calls=[ToolCall(call_id="1", name="read_node_evidence", arguments={"candidate_ids": ["cand_001"]})])
        if self.step == 2:
            return Decision(action="tool", tool_calls=[ToolCall(call_id="2", name="view_pages", arguments={"page_ids": ["page_001"]})])
        self.saw_attachment = bool(self.attachments)
        return Decision(action="answer", final_answer=FinalAnswer(status="answered", answer_blocks=[AnswerBlock(text="The chart is visible on the page.", evidence_ids=["obs_002"])], covered_aspects=["chart"]))

    def repair_structured_output(self, operation, raw_output):
        raise AssertionError("visual scripted output should not need repair")

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def close(self):
        self.attachments.clear()
        self.closed = True


class AutoVisualSession:
    vision = True

    def __init__(self):
        self.must_finalize = False
        self.attachments = {}
        self.saw_attachment = False

    def plan_or_clarify(self, request):
        return QueryPlan(standalone_query=request.question, required_aspects=["figure"], visual_intent=True)

    def decide(self, request, context, *, must_finalize=False):
        self.must_finalize = must_finalize
        return Decision(
            action="answer",
            final_answer=FinalAnswer(
                status="answered",
                answer_blocks=[AnswerBlock(text="The figure is visible.", evidence_ids=["obs_001"])],
                covered_aspects=["figure"],
            ),
        )

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = {"media_type": media_type, "data_base64": data_base64}

    def close(self):
        self.saw_attachment = bool(self.attachments)
        self.attachments.clear()


def test_visual_observation_uses_page_citation_without_persisting_bytes():
    research = VisualResearch()
    session = VisualSession()
    request = TurnRequest(turn_id="turn_1", conversation_id="conv_1", question="What does the chart show?", scope_doc_ids=["doc_1"], documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="report.pdf", page_count=1)])
    runner = ResearchTurnRunner(research, lambda: session, max_actions=8, max_no_progress_actions=3)

    result = runner.run(request)

    assert isinstance(result, TurnResult)
    assert result.citations[0].source_kind == "rendered_page"
    assert result.citations[0].physical_page == 1
    assert session.saw_attachment
    assert session.closed
    assert "data_base64" not in result.model_dump_json()
    assert "iVBORw0KGgo" not in result.model_dump_json()


def test_research_progress_reports_safe_evidence_timeline():
    research = VisualResearch()
    session = VisualSession()
    events = []
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What does the chart show?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="pdf",
                doc_name="report.pdf",
                page_count=1,
            )
        ],
    )

    result = ResearchTurnRunner(
        research, lambda: session, max_actions=8, max_no_progress_actions=3
    ).run(request, progress=events.append)
    messages = [event.message for event in events]

    assert result.outcome == "answered"
    assert any(message.startswith("正在查询：") for message in messages)
    assert any(message.startswith("正在阅读视觉证据：") for message in messages)
    assert "信息已收集完成，准备组织答案" in messages
    assert "现在输出结果" in messages
    assert events[-1].kind == "complete"


def test_visual_intent_bootstraps_rendered_evidence_without_forcing_finalization():
    research = VisualResearch()
    session = AutoVisualSession()
    request = TurnRequest(turn_id="turn_1", conversation_id="conv_1", question="What does the figure show?", scope_doc_ids=["doc_1"], documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="report.pdf", page_count=1)])
    runner = ResearchTurnRunner(research, lambda: session, max_actions=8, max_no_progress_actions=3)

    result = runner.run(request)

    assert isinstance(result, TurnResult)
    assert result.outcome == "answered"
    assert result.citations[0].source_kind == "rendered_page"
    assert session.must_finalize is False
    assert session.saw_attachment


class RepeatedVisualCitationSession:
    vision = True

    def __init__(self):
        self.step = 0
        self.attachments = {}

    def plan_or_clarify(self, request):
        return QueryPlan(
            standalone_query=request.question,
            required_aspects=["chart"],
            visual_intent=False,
        )

    def decide(self, request, context, *, must_finalize=False):
        self.step += 1
        if self.step == 1:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="read",
                        name="read_node_evidence",
                        arguments={"candidate_ids": ["cand_001"]},
                    )
                ],
            )
        if self.step in {2, 3}:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id=f"view-{self.step}",
                        name="view_pages",
                        arguments={"page_ids": ["page_001"]},
                    )
                ],
            )
        return Decision(
            action="answer",
            final_answer=FinalAnswer(
                status="answered",
                answer_blocks=[
                    AnswerBlock(
                        text=(
                            "The chart is on the page.\ue000cite\ue002"
                            "obs_003\ue001"
                        ),
                        evidence_ids=["obs_002"],
                    ),
                    AnswerBlock(
                        text="The chart contains the reported values.",
                        evidence_ids=["obs_003"],
                    ),
                ],
                covered_aspects=["chart"],
            ),
        )

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = media_type

    def close(self):
        self.attachments.clear()


def test_repeated_page_citations_are_rendered_once_in_result_list():
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="Describe the chart.",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="pdf",
                doc_name="report.pdf",
                page_count=1,
            )
        ],
    )
    session = RepeatedVisualCitationSession()

    result = ResearchTurnRunner(
        VisualResearch(), lambda: session, max_actions=8, max_no_progress_actions=3
    ).run(request)

    assert len(result.citations) == 1
    assert result.citations[0].physical_page == 1
    assert result.assistant_content.count("[cite_001]") == 2
    assert "\ue000" not in result.assistant_content
    assert "obs_003" not in result.assistant_content


class MultiPageVisualResearch(VisualResearch):
    def search(self, query, doc_ids, *, levels=None, top_k=20):
        return {
            "node_hits": [
                {
                    "doc_id": "doc_1",
                    "node_id": "0001",
                    "document_revision": REVISION,
                    "match_level": "node",
                    "rank": 1,
                },
                {
                    "doc_id": "doc_1",
                    "node_id": "0002",
                    "document_revision": REVISION,
                    "match_level": "node",
                    "rank": 2,
                },
            ],
            "document_hits": [],
            "warnings": [],
            "visible_top_k": 1,
        }

    def evidence_refs(self, node_refs):
        return [
            {
                "doc_id": "doc_1",
                "node_id": ref["node_id"],
                "document_revision": REVISION,
                "page_refs": [
                    {
                        "doc_id": "doc_1",
                        "document_revision": REVISION,
                        "physical_page": 8 if ref["node_id"] == "0001" else 2,
                    }
                ],
                "extracted_asset_refs": [],
            }
            for ref in node_refs
        ]


class PageLocationSession:
    vision = True

    def __init__(self):
        self.steps = []
        self.attachments = {}

    def plan_or_clarify(self, request):
        return QueryPlan(
            standalone_query=request.question,
            required_aspects=["framework diagram page"],
            visual_intent=True,
        )

    def decide(self, request, context, *, must_finalize=False):
        self.steps.append((must_finalize, context["candidate_pool"]["cursor"]))
        if len(self.steps) == 1:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="inspect",
                        name="inspect_more_candidates",
                        arguments={"count": 1},
                    )
                ],
            )
        if len(self.steps) == 2:
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="read",
                        name="read_node_evidence",
                        arguments={"candidate_ids": ["cand_002"]},
                    )
                ],
            )
        if len(self.steps) == 3:
            page_id = next(
                item["page_id"]
                for item in context["registered_refs"]["page_refs"]
                if item["ref"].get("physical_page") == 2
            )
            return Decision(
                action="tool",
                tool_calls=[
                    ToolCall(
                        call_id="view",
                        name="view_pages",
                        arguments={"page_ids": [page_id]},
                    )
                ],
            )
        visual_observation_id = next(
            item["observation_id"]
            for item in context["observations"]
            if item["source_kind"] == "rendered_page"
            and item["source_ref"].get("physical_page") == 2
        )
        return Decision(
            action="answer",
            final_answer=FinalAnswer(
                status="answered",
                answer_blocks=[
                    AnswerBlock(
                        text="The framework diagram is on physical page 2.",
                        evidence_ids=[visual_observation_id],
                    )
                ],
                covered_aspects=["framework diagram page"],
            ),
        )

    def add_attachment(self, attachment_ref, media_type, data_base64):
        self.attachments[attachment_ref] = media_type

    def close(self):
        self.attachments.clear()


def test_page_location_search_continues_after_first_visual_candidate():
    research = MultiPageVisualResearch()
    session = PageLocationSession()
    request = TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="Which page contains the framework diagram?",
        scope_doc_ids=["doc_1"],
        documents=[
            DocumentSummary(
                doc_id="doc_1",
                document_revision=REVISION,
                document_type="pdf",
                doc_name="report.pdf",
                page_count=10,
            )
        ],
    )

    result = ResearchTurnRunner(
        research, lambda: session, max_actions=10, max_no_progress_actions=3
    ).run(request)

    assert result.outcome == "answered"
    assert result.citations[0].physical_page == 2
    assert len(session.steps) == 4
    assert all(not must_finalize for must_finalize, _ in session.steps[:3])


def test_visual_tools_reject_invalid_base64():
    request = TurnRequest(turn_id="turn_1", conversation_id="conv_1", question="q", scope_doc_ids=["doc_1"], documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="pdf", doc_name="report.pdf", page_count=1)])
    context = ResearchContext.create(request)
    context.page_refs["page_001"] = {"doc_id": "doc_1", "document_revision": REVISION, "physical_page": 1}

    class InvalidBytes(FakeResearch):
        def rendered_pages(self, refs):
            return [{"page_ref": dict(refs[0]), "media_type": "image/png", "data_base64": "not-base64"}]

    tools = ResearchTools(InvalidBytes(), context, vision=True)
    import pytest
    from pageindex_agent.research.state import ResearchContractError

    with pytest.raises(ResearchContractError, match="invalid rendered"):
        tools.execute("view_pages", {"page_ids": ["page_001"]})

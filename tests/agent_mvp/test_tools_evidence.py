from __future__ import annotations

from examples.react_agent.contracts import (
    AssetRef,
    NodeRef,
    PageRef,
    QueryPlan,
)
from examples.react_agent.state import AgentRunState
from examples.react_agent.tools import ToolExecutor


REVISION = "sha256:" + "a" * 64
ASSET_ID = "asset-" + "b" * 64


class QuietTrace:
    def tool_started(self, *args, **kwargs):
        return None

    def tool_completed(self, *args, **kwargs):
        return None

    def tool_failed(self, *args, **kwargs):
        return None


class EvidenceClient:
    def __init__(self) -> None:
        self.called_paths: list[str] = []

    def evidence_refs(self, refs, *, step):
        self.called_paths.append("/agent/evidence/refs")
        results = []
        for index, ref in enumerate(refs):
            if ref["node_id"].startswith("md"):
                value = {
                    **ref,
                    "line_range": {
                        "doc_id": ref["doc_id"],
                        "document_revision": ref["document_revision"],
                        "start_line": 3,
                        "end_line": 4,
                    },
                }
            else:
                value = {
                    **ref,
                    "page_refs": [
                        {
                            "doc_id": ref["doc_id"],
                            "document_revision": ref["document_revision"],
                            "physical_page": 1,
                        }
                    ],
                    "extracted_asset_refs": [
                        {
                            "doc_id": ref["doc_id"],
                            "document_revision": ref["document_revision"],
                            "asset_id": ASSET_ID,
                        }
                    ],
                }
            results.append({"input_index": index, "value": value})
        return {"results": results}

    def line_ranges(self, refs, *, step):
        self.called_paths.append("/agent/evidence/lines")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        "line_range_ref": ref,
                        "blocks": [
                            {
                                "content_type": "text",
                                "line_start": ref["start_line"],
                                "line_end": ref["end_line"],
                                "text": "Rollback safely.",
                            }
                        ],
                        "text": "Rollback safely.",
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    def parsed_pages(self, refs, *, step):
        self.called_paths.append("/agent/evidence/pages")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        "page_ref": ref,
                        "text": "Quarterly report evidence",
                        "blocks": [
                            {
                                "page": ref["physical_page"],
                                "content_type": "text",
                                "text": "Quarterly report evidence",
                            }
                        ],
                        "asset_refs": [
                            {
                                "doc_id": ref["doc_id"],
                                "document_revision": ref["document_revision"],
                                "asset_id": ASSET_ID,
                            }
                        ],
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    def rendered_pages(self, refs, *, step):
        self.called_paths.append("/agent/evidence/rendered-pages")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        "rendered_page_ref": {**ref, "render_profile": "png@200dpi"},
                        "media_type": "image/png",
                        "format": "png",
                        "dpi": 200,
                        "render_profile": "png@200dpi",
                        "cached": False,
                        "data_base64": "aW1hZ2U=",
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    def assets(self, refs, *, step):
        self.called_paths.append("/agent/evidence/assets")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        "asset_ref": ref,
                        "media_type": "image/png",
                        "metadata": {"kind": "chart"},
                        "data_base64": "aW1hZ2U=",
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }


def make_executor() -> tuple[ToolExecutor, EvidenceClient]:
    client = EvidenceClient()
    return (
        ToolExecutor(
            client,
            QuietTrace(),
            candidate_batch_size=5,
            vision_enabled=True,
        ),
        client,
    )


def make_state(node_ref: NodeRef) -> AgentRunState:
    state = AgentRunState(
        run_id="run_001",
        original_question="question",
        query_plan=QueryPlan(
            standalone_query="question", required_aspects=["answer"]
        ),
    )
    state.refs.add_node(node_ref)
    return state


def test_read_node_text_routes_markdown_to_lines():
    executor, client = make_executor()
    ref = NodeRef(doc_id="doc-a", node_id="md-node", document_revision=REVISION)
    state = make_state(ref)

    observation = executor.read_node_text(
        state,
        node_refs=[ref.model_dump()],
        decision_summary="read direct evidence",
        evidence_assessment={"sufficient": False, "missing_aspects": ["rollback"]},
        step=1,
    )

    assert observation.payload["evidence"][0]["text"] == "Rollback safely."
    assert observation.payload["evidence"][0]["observation_id"] == "obs_001"
    assert len(state.citations) == 0
    assert client.called_paths == ["/agent/evidence/refs", "/agent/evidence/lines"]


def test_read_node_text_routes_pdf_and_exposes_visual_candidates():
    executor, client = make_executor()
    ref = NodeRef(doc_id="doc-a", node_id="pdf-node", document_revision=REVISION)
    state = make_state(ref)

    observation = executor.read_node_text(
        state,
        node_refs=[ref.model_dump()],
        decision_summary="read report section",
        evidence_assessment={
            "sufficient": False,
            "missing_aspects": ["chart values"],
        },
        step=2,
    )

    evidence = observation.payload["evidence"][0]
    assert "Quarterly report" in evidence["text"]
    assert evidence["visual_candidates"][0]["type"] == "rendered_page"
    assert "data_base64" not in str(observation.payload)
    assert client.called_paths == ["/agent/evidence/refs", "/agent/evidence/pages"]


def test_view_pages_returns_image_attachment_without_base64_payload():
    executor, _client = make_executor()
    node_ref = NodeRef(
        doc_id="doc-a", node_id="pdf-node", document_revision=REVISION
    )
    state = make_state(node_ref)
    page_ref = PageRef(doc_id="doc-a", document_revision=REVISION, physical_page=1)
    state.refs.add_page(page_ref)

    observation = executor.view_pages(
        state,
        page_refs=[page_ref.model_dump()],
        decision_summary="text omits chart values",
        evidence_assessment={"sufficient": False, "needs_visual": True},
        step=3,
    )

    assert len(observation.images) == 1
    assert observation.images[0].media_type == "image/png"
    assert observation.images[0].data_base64 == "aW1hZ2U="
    assert "aW1hZ2U=" not in str(observation.payload)


def test_view_assets_returns_unaccepted_observation():
    executor, _client = make_executor()
    node_ref = NodeRef(
        doc_id="doc-a", node_id="pdf-node", document_revision=REVISION
    )
    state = make_state(node_ref)
    asset_ref = AssetRef(doc_id="doc-a", document_revision=REVISION, asset_id=ASSET_ID)
    state.refs.add_asset(asset_ref)

    observation = executor.view_assets(
        state,
        asset_refs=[asset_ref.model_dump()],
        decision_summary="inspect extracted chart",
        evidence_assessment={"sufficient": False, "needs_visual": True},
        step=4,
    )

    assert observation.images[0].observation_id == "obs_001"
    assert len(state.citations) == 0


def test_explore_page_window_registers_adjacent_candidates():
    executor, client = make_executor()
    client.document_descriptors = lambda refs, *, step: {
        "results": [
            {
                "input_index": 0,
                "value": {
                    "doc_id": refs[0]["doc_id"],
                    "document_revision": refs[0]["document_revision"],
                    "document_type": "pdf",
                    "doc_name": "paper.pdf",
                    "doc_description": "",
                    "page_count": 3,
                },
            }
        ]
    }
    ref = NodeRef(doc_id="doc-a", node_id="pdf-node", document_revision=REVISION)
    state = make_state(ref)
    anchor = PageRef(doc_id="doc-a", document_revision=REVISION, physical_page=2)
    state.refs.add_page(anchor)

    observation = executor.explore_page_window(
        state,
        anchor_page_ref=anchor.model_dump(),
        before=1,
        after=1,
        decision_summary="inspect possible continuation pages",
        step=5,
    )

    assert [item["physical_page"] for item in observation.payload["candidate_page_refs"]] == [1, 2, 3]
    assert ("doc-a", REVISION, 1) in state.refs.pages
    assert ("doc-a", REVISION, 3) in state.refs.pages

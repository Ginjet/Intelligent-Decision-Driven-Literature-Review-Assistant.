from __future__ import annotations

from examples.react_agent.contracts import DocumentRef, NodeRef, QueryPlan
from examples.react_agent.state import AgentRunState
from examples.react_agent.tools import ToolExecutor


REVISION = "sha256:" + "a" * 64


class QuietTrace:
    def tool_started(self, *args, **kwargs):
        return None

    def tool_completed(self, *args, **kwargs):
        return None

    def tool_failed(self, *args, **kwargs):
        return None


class CatalogClient:
    def __init__(self) -> None:
        self.called_paths: list[str] = []

    def list_documents(self, *, cursor=None, limit=None, step):
        self.called_paths.append("/agent/documents")
        return {
            "documents": [
                {"doc_id": "doc-a", "document_revision": REVISION}
            ],
            "next_cursor": None,
        }

    def document_descriptors(self, refs, *, step):
        self.called_paths.append("/agent/documents/descriptors")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        **ref,
                        "document_type": "md",
                        "doc_name": "Guide",
                        "doc_description": "",
                        "line_count": 4,
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    def search(self, payload, *, step):
        self.called_paths.append("/agent/search")
        hits = [
            {
                "doc_id": "doc-a",
                "document_revision": REVISION,
                "node_id": f"n{rank}",
                "match_level": "node",
                "rank": rank,
            }
            for rank in range(1, 13)
        ]
        return {
            "mode_used": "semantic_rerank",
            "visible_top_k": 10,
            "candidate_pool_size": len(hits),
            "document_hits": [
                {
                    "doc_id": "doc-a",
                    "document_revision": REVISION,
                    "match_level": "document",
                    "rank": 1,
                }
            ],
            "node_hits": hits,
            "warnings": [],
            "diagnostics": {},
        }

    def node_descriptors(self, refs, *, step):
        self.called_paths.append("/agent/nodes/descriptors")
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        **ref,
                        "title": f"Title {ref['node_id']}",
                        "summary": "summary",
                        "has_children": True,
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    def document_tree(self, document_ref, token_budget, *, step):
        self.called_paths.append("/agent/tree")
        return {
            **document_ref,
            "requires_navigation": False,
            "estimated_tokens": 10,
            "tree": [
                {
                    **document_ref,
                    "node_id": "root",
                    "title": "Root",
                    "summary": "",
                    "has_children": True,
                    "nodes": [
                        {
                            **document_ref,
                            "node_id": "child",
                            "title": "Child",
                            "summary": "",
                            "has_children": False,
                        }
                    ],
                }
            ],
        }

    def node_guide(self, payload, *, step):
        self.called_paths.append("/agent/tree/node-guide")
        ref = payload["node_ref"]
        return {
            "doc_id": ref["doc_id"],
            "document_revision": ref["document_revision"],
            "parent": {"node_id": "parent", "summary": "parent summary"},
            "node": {"node_id": ref["node_id"], "summary": "current summary"},
            "children": [{"node_id": "child", "summary": "child summary"}],
            "next_cursor": None,
        }


def make_executor() -> tuple[ToolExecutor, CatalogClient]:
    client = CatalogClient()
    return (
        ToolExecutor(
            client,
            QuietTrace(),
            candidate_batch_size=5,
            vision_enabled=True,
        ),
        client,
    )


def make_state() -> AgentRunState:
    return AgentRunState(
        run_id="run_001",
        original_question="question",
        query_plan=QueryPlan(
            standalone_query="question", required_aspects=["answer"]
        ),
    )


def test_search_registers_full_pool_and_returns_first_five():
    executor, _client = make_executor()
    state = make_state()

    observation = executor.search_documents(
        state,
        query="rewritten question",
        purpose="primary",
        mode="auto",
        decision_summary="fixed bootstrap search",
        step=0,
    )

    assert observation.payload["pool_id"] == "pool_001"
    assert len(observation.payload["candidates"]) == 5
    assert state.candidate_pools["pool_001"].cursor == 5
    assert len(state.candidate_pools["pool_001"].node_hits) == 12
    assert len(state.refs.nodes) == 12


def test_inspect_more_candidates_uses_next_unseen_window():
    executor, client = make_executor()
    state = make_state()
    executor.search_documents(
        state,
        query="question",
        purpose="primary",
        mode="auto",
        decision_summary="bootstrap",
        step=0,
    )
    search_calls = client.called_paths.count("/agent/search")

    observation = executor.inspect_more_candidates(
        state,
        pool_id="pool_001",
        count=5,
        decision_summary="need more recall",
        step=1,
    )

    assert [item["rank"] for item in observation.payload["candidates"]] == [
        6,
        7,
        8,
        9,
        10,
    ]
    assert client.called_paths.count("/agent/search") == search_calls


def test_descriptor_visual_items_register_viewable_candidates():
    executor, client = make_executor()
    state = make_state()

    def visual_descriptors(refs, *, step):
        del step
        return {
            "results": [
                {
                    "input_index": index,
                    "value": {
                        **ref,
                        "title": "Method",
                        "summary": "Method overview.",
                        "has_children": False,
                        "visual_items": [
                            {
                                "visual_id": "v0001",
                                "type": "image",
                                "page": 2,
                                "caption": "Overall architecture.",
                                "asset_id": "asset-" + "b" * 64,
                            }
                        ],
                    },
                }
                for index, ref in enumerate(refs)
            ]
        }

    client.node_descriptors = visual_descriptors
    executor.search_documents(
        state,
        query="architecture",
        purpose="visual discovery",
        mode="auto",
        decision_summary="find framework figure candidates",
        step=0,
    )

    assert ("doc-a", REVISION, 2) in state.refs.pages
    assert ("doc-a", REVISION, "asset-" + "b" * 64) in state.refs.assets


def test_node_guide_registers_parent_current_and_children():
    executor, _client = make_executor()
    state = make_state()
    ref = NodeRef(doc_id="doc-a", node_id="current", document_revision=REVISION)
    state.refs.add_node(ref)

    observation = executor.get_node_guide(
        state,
        node_ref=ref.model_dump(),
        cursor=None,
        limit=20,
        decision_summary="inspect local context",
        step=2,
    )

    assert observation.payload["parent"]["node_id"] == "parent"
    assert observation.payload["children"][0]["node_id"] == "child"
    assert {key[2] for key in state.refs.nodes} == {"parent", "current", "child"}


def test_document_tree_and_document_listing_register_returned_refs():
    executor, _client = make_executor()
    state = make_state()

    listing = executor.list_documents(
        state, decision_summary="inspect workspace", step=3
    )
    document_ref = DocumentRef(doc_id="doc-a", document_revision=REVISION)
    tree = executor.get_document_tree(
        state,
        document_ref=document_ref.model_dump(),
        token_budget=4000,
        decision_summary="inspect document structure",
        step=4,
    )

    assert listing.payload["documents"][0]["doc_name"] == "Guide"
    assert tree.payload["requires_navigation"] is False
    assert {key[2] for key in state.refs.nodes} == {"root", "child"}


def test_document_tree_registers_root_nodes_when_navigation_is_required():
    executor, client = make_executor()
    state = make_state()
    document_ref = DocumentRef(doc_id="doc-a", document_revision=REVISION)
    state.refs.add_document(document_ref)

    def oversized_tree(_document_ref, _token_budget, *, step):
        client.called_paths.append("/agent/tree")
        return {
            **document_ref.model_dump(),
            "requires_navigation": True,
            "estimated_tokens": 11750,
            "root_nodes": [
                {
                    "node_id": "root-a",
                    "title": "Abstract",
                    "summary": "paper summary",
                    "has_children": False,
                },
                {
                    "node_id": "root-b",
                    "title": "Method",
                    "summary": "method summary",
                    "has_children": True,
                },
            ],
        }

    client.document_tree = oversized_tree

    observation = executor.get_document_tree(
        state,
        document_ref=document_ref.model_dump(),
        token_budget=500,
        decision_summary="navigate oversized tree",
        step=5,
    )

    assert observation.payload["requires_navigation"] is True
    assert [item["node_id"] for item in observation.payload["root_nodes"]] == [
        "root-a",
        "root-b",
    ]
    assert {(key[0], key[1], key[2]) for key in state.refs.nodes} == {
        ("doc-a", REVISION, "root-a"),
        ("doc-a", REVISION, "root-b"),
    }


def test_visual_tools_are_removed_from_schema_when_disabled():
    executor, _client = make_executor()
    executor.vision_enabled = False

    names = {spec["name"] for spec in executor.specs()}

    assert "view_pages" not in names
    assert "view_assets" not in names

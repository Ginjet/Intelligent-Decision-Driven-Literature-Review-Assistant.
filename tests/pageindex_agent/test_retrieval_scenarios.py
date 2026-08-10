from __future__ import annotations

import json

import pytest

from pageindex_agent.domain import DocumentSummary, TurnRequest
from pageindex_agent.research.state import ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import FakeResearch, REVISION


def _request(*, document_type: str = "md", page_count: int | None = None) -> TurnRequest:
    return TurnRequest(
        turn_id="turn_1",
        conversation_id="conv_1",
        question="What is the deadline?",
        scope_doc_ids=["doc_1"],
        documents=[DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type=document_type, doc_name="notes.md", line_count=12, page_count=page_count)],
    )


class TaskBoundTools(ResearchTools):
    """Bind direct retrieval probes to the task created for that probe."""

    _research_names = {"search", "continue_result", "inspect", "read_text", "locate_page", "view_page", "view_asset", "record_visual_findings"}

    def __init__(self, view, context, **kwargs):
        super().__init__(view, context, **kwargs)
        super().execute("manage_research_ledger", {"objective": "track retrieval probe", "action": "create", "new_items": [{"kind": "evidence_task", "text": "retrieve the requested evidence"}], "updates": []})

    def execute(self, name, arguments):
        payload = dict(arguments)
        if name in self._research_names:
            payload.setdefault("evidence_task_ids", ["et_001"])
        return super().execute(name, payload)


def test_search_returns_uniform_navigation_envelope_and_no_long_term_candidate_pool():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    result = tools.execute("search", {"objective": "find the deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    projected = context.model_context()

    assert result["status"] == "progress"
    assert set(result) == {"objective", "status", "effect", "handles", "observations", "navigation", "continuation", "warnings", "error"}
    assert result["observations"] == []
    assert result["handles"][0]["handle"] == "h_001"
    assert "candidate_pool" not in projected["research_state"]
    assert "candidates" not in projected["research_state"]
    assert "document_revision" not in json.dumps(projected)


def test_objective_is_required_and_query_is_only_search_input():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)
    rejected = tools.execute("search", {"bm25_query": "deadline", "semantic_query": "deadline"})
    assert rejected["error"]["code"] == "invalid_model_output"
    assert rejected["error"]["retryable"] is True
    assert rejected["error"]["details"]["required_fields"] == [
        "objective",
        "bm25_query",
        "semantic_query",
        "doc_ids",
        "evidence_task_ids",
    ]
    schemas = {item["name"]: item for item in tools.schemas()}
    assert "bm25_query" in schemas["search"]["parameters"]["properties"]
    assert "semantic_query" in schemas["search"]["parameters"]["properties"]
    assert "query" not in schemas["search"]["parameters"]["properties"]
    assert all(
        "bm25_query" not in item["parameters"]["properties"]
        and "semantic_query" not in item["parameters"]["properties"]
        for name, item in schemas.items()
        if name != "search"
    )


def test_single_document_still_requires_model_doc_selection_and_lists_legal_ids():
    research = FakeResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context)

    result = tools.execute(
        "read_text",
        {"objective": "read lines", "start_line": 1, "end_line": 2},
    )

    assert result["error"]["code"] == "document_ambiguous"
    assert result["error"]["retryable"] is True
    assert result["error"]["details"]["allowed_values"]["doc_id"] == ["doc_1"]
    assert research.calls == []


def test_natural_locator_injects_frozen_revision():
    class CaptureLineResearch(FakeResearch):
        def __init__(self):
            super().__init__()
            self.line_refs = []

        def evidence_lines(self, refs):
            self.line_refs.extend(dict(ref) for ref in refs)
            return super().evidence_lines(refs)

    research = CaptureLineResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context)
    result = tools.execute(
        "read_text",
        {
            "objective": "read lines",
            "doc_id": "doc_1",
            "start_line": 1,
            "end_line": 2,
        },
    )

    assert result["status"] == "progress"
    assert research.line_refs == [
        {
            "doc_id": "doc_1",
            "document_revision": REVISION,
            "start_line": 1,
            "end_line": 2,
        }
    ]
    assert context.refs.pinned_revisions == {"doc_1": REVISION}


def test_system_owned_fields_are_rejected_with_legal_field_list():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    result = tools.execute(
        "inspect",
        {
            "objective": "inspect node",
            "doc_id": "doc_1",
            "node_id": "0001",
            "document_revision": REVISION,
            "cursor": "2",
            "limit": 10,
            "token_budget": 100,
        },
    )

    assert result["error"]["code"] == "invalid_model_output"
    assert result["error"]["retryable"] is True
    assert result["error"]["details"]["allowed_fields"] == [
        "objective",
        "handles",
        "doc_id",
        "node_id",
        "evidence_task_ids",
    ]
    assert "document_revision" not in result["error"]["details"]["allowed_fields"]


def test_search_rejects_backend_revision_that_differs_from_frozen_scope():
    class StaleSearchResearch(FakeResearch):
        def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
            hit = self.list_hit()
            hit["document_revision"] = "sha256:" + "b" * 64
            return {
                "node_hits": [hit],
                "document_hits": [],
                "warnings": [],
                "visible_top_k": 1,
            }

    context = ResearchContext.create(_request())
    tools = TaskBoundTools(StaleSearchResearch(), context)

    with pytest.raises(ResearchContractError) as error:
        tools.execute("search", {"objective": "find answer", "bm25_query": "answer", "semantic_query": "answer"})

    assert error.value.code == "stale_revision"
    assert context.refs.pinned_revisions == {"doc_1": REVISION}


def test_candidate_handle_is_consumed_after_read_and_unknown_handle_is_blocked():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)
    tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    result = tools.execute("read_text", {"objective": "confirm deadline", "handles": ["h_001"]})
    assert result["status"] == "progress"
    assert result["observations"][0]["observation_id"] == "obs_001"
    assert not context.handles.has("h_001")
    repeated = tools.execute("read_text", {"objective": "read the expired handle", "handles": ["h_001"]})
    assert repeated["status"] == "blocked"
    assert repeated["error"]["code"] == "handle_expired"


def test_duplicate_search_returns_duplicate_without_progress_for_same_identity():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)
    first = tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    repeated = tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    assert first["status"] == "progress"
    assert repeated["status"] == "no_match"
    assert repeated["warnings"][0]["code"] == "duplicate_without_progress"


def test_direct_line_coordinate_reads_without_search():
    research = FakeResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context)
    result = tools.execute(
        "read_text",
        {"objective": "confirm the deadline", "doc_id": "doc_1", "start_line": 2, "end_line": 4},
    )
    assert result["status"] == "progress"
    assert research.calls == ["evidence_lines"]


def test_search_inspect_read_text_closes_handle_chain():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    search = tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    candidate = search["handles"][0]["handle"]
    inspected = tools.execute("inspect", {"objective": "inspect deadline node", "handles": [candidate]})

    assert not context.handles.has(candidate)
    expired = tools.execute("read_text", {"objective": "read old candidate", "handles": [candidate]})
    assert expired["error"]["code"] == "handle_expired"
    node = next(item for item in inspected["handles"] if item["kind"] == "node")
    assert inspected["effect"]["new_actionable_handles"] == 1
    assert tools.execute("read_text", {"objective": "read deadline", "handles": [node["handle"]]})["observations"]


def test_inspect_handle_ignores_echoed_document_locator_metadata():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)
    search = tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})
    candidate = search["handles"][0]["handle"]

    result = tools.execute(
        "inspect",
        {
            "objective": "inspect candidate",
            "handles": [candidate],
            "doc_id": "doc_1",
            "node_id": None,
        },
    )

    assert result["status"] == "progress"
    assert any(item["kind"] == "node" for item in result["handles"])


def test_inspect_uses_system_owned_guide_defaults():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    result = tools.execute(
        "inspect",
        {
            "objective": "inspect node",
            "handles": None,
            "doc_id": "doc_1",
            "node_id": "0001",
        },
    )

    assert result["status"] == "progress"


def test_node_guide_cursor_is_hidden_behind_system_continuation():
    class PaginatedGuideResearch(FakeResearch):
        def __init__(self):
            super().__init__()
            self.guide_cursors = []

        def node_guide(self, node_ref, *, cursor=None, limit=50):
            self.guide_cursors.append(cursor)
            child = "0002" if cursor is None else "0003"
            return {
                "node": {"node_id": node_ref["node_id"], "summary": "Current"},
                "children": [{"node_id": child, "summary": f"Child {child}"}],
                "next_cursor": "backend-cursor-2" if cursor is None else None,
            }

    research = PaginatedGuideResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context, formal=True)

    first = tools.execute(
        "inspect",
        {"objective": "inspect node", "doc_id": "doc_1", "node_id": "0001"},
    )
    continuation_id = first["continuation"]["continuation_id"]
    second = tools.execute(
        "continue_result",
        {"objective": "show more children", "continuation_id": continuation_id},
    )

    assert "cursor" not in json.dumps(first)
    assert research.guide_cursors == [None, "backend-cursor-2"]
    assert any(
        item.get("ref", {}).get("node_id") == "0003"
        for item in second["navigation"]
    )


def test_ledger_correction_lists_statuses_for_current_item_kind():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    result = tools.execute(
        "manage_research_ledger",
        {
            "objective": "close task",
            "action": "update",
            "new_items": [],
            "updates": [
                {
                    "item_id": "et_001",
                    "status": "satisfied",
                    "resolution": "done",
                    "reason": "",
                    "evidence_ids": [],
                    "history_citation_refs": [],
                }
            ],
        },
    )

    assert result["error"]["code"] == "invalid_ledger_revision"
    assert result["error"]["retryable"] is True
    assert result["error"]["details"]["allowed_values"]["status_by_item"]["et_001"] == [
        "supported",
        "conflicted",
        "insufficient",
        "blocked",
        "cancelled",
    ]


def test_locator_conflict_names_received_forms_and_repair():
    context = ResearchContext.create(_request(document_type="pdf", page_count=2))
    tools = TaskBoundTools(FakeResearch(), context)
    candidate = tools.execute("search", {"objective": "find page", "bm25_query": "deadline", "semantic_query": "deadline"})["handles"][0]["handle"]

    result = tools.execute(
        "locate_page",
        {
            "objective": "locate page",
            "handles": [candidate],
            "doc_id": "doc_1",
            "physical_page": 1,
        },
    )

    assert result["error"]["code"] == "invalid_model_output"
    assert "received handles, doc_id+physical_page" in result["error"]["message"]
    assert "set unused fields to null" in result["error"]["message"]


def test_direct_node_inspect_returns_readable_node_handle():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)

    inspected = tools.execute("inspect", {"objective": "inspect node", "doc_id": "doc_1", "node_id": "0001"})
    node = next(item for item in inspected["handles"] if item["kind"] == "node")

    result = tools.execute("read_text", {"objective": "read node", "handles": [node["handle"]]})
    assert result["status"] == "progress"
    assert result["observations"][0]["source_kind"] == "markdown_lines"


def test_node_read_does_not_add_node_id_to_page_refs():
    class PageEvidenceResearch(FakeResearch):
        def __init__(self):
            super().__init__()
            self.page_refs = []

        def evidence_refs(self, node_refs):
            self.calls.append("evidence_refs")
            return [
                {
                    "doc_id": "doc_1",
                    "node_id": ref["node_id"],
                    "document_revision": REVISION,
                    "page_refs": [
                        {
                            "doc_id": "doc_1",
                            "document_revision": REVISION,
                            "physical_page": 2,
                        }
                    ],
                }
                for ref in node_refs
            ]

        def parsed_pages(self, refs, include=("text", "blocks", "assets")):
            self.page_refs.extend(dict(ref) for ref in refs)
            return super().parsed_pages(refs, include)

    research = PageEvidenceResearch()
    context = ResearchContext.create(_request(document_type="pdf", page_count=2))
    tools = TaskBoundTools(research, context)

    inspected = tools.execute(
        "inspect", {"objective": "inspect node", "doc_id": "doc_1", "node_id": "0001"}
    )
    node = next(item for item in inspected["handles"] if item["kind"] == "node")
    result = tools.execute("read_text", {"objective": "read page", "handles": [node["handle"]]})

    assert result["observations"]
    assert research.page_refs == [
        {"doc_id": "doc_1", "document_revision": REVISION, "physical_page": 2}
    ]


def test_page_handle_can_read_parsed_pdf_text():
    request = _request(document_type="pdf", page_count=2)
    context = ResearchContext.create(request)
    tools = TaskBoundTools(FakeResearch(), context)

    located = tools.execute("locate_page", {"objective": "locate page", "doc_id": "doc_1", "physical_page": 2})
    page = next(item for item in located["handles"] if item["kind"] == "page")
    result = tools.execute("read_text", {"objective": "read page", "handles": [page["handle"]]})

    assert result["status"] == "progress"
    assert result["observations"][0]["source_kind"] == "pdf_page"


def test_document_tree_root_child_grandchild_navigation_reaches_evidence():
    class TreeResearch(FakeResearch):
        def document_tree(self, document_ref, token_budget):
            return {
                "requires_navigation": True,
                "estimated_tokens": 9999,
                "root_nodes": [{"node_id": "0001", "summary": "Root", "has_children": True}],
            }

        def node_descriptors(self, refs):
            return [{"doc_id": ref["doc_id"], "node_id": ref["node_id"], "document_revision": REVISION, "summary": f"Node {ref['node_id']}"} for ref in refs]

        def node_guide(self, node_ref, *, cursor=None, limit=50):
            children = {"0001": ["0002"], "0002": ["0003"], "0003": []}[node_ref["node_id"]]
            return {
                "node": {"node_id": node_ref["node_id"], "summary": "Current"},
                "children": [{"node_id": node_id, "summary": f"Child {node_id}"} for node_id in children],
                "next_cursor": None,
            }

    context = ResearchContext.create(_request())
    tools = TaskBoundTools(TreeResearch(), context)
    tree = tools.execute("inspect", {"objective": "open document tree", "doc_id": "doc_1"})
    root = next(item for item in tree["handles"] if item["kind"] == "node")
    first = tools.execute("inspect", {"objective": "open first child", "handles": [root["handle"]]})
    child_id = next(item["handle"] for item in first["navigation"] if item["kind"] == "child")
    child = next(item for item in first["handles"] if item["handle"] == child_id)
    second = tools.execute("inspect", {"objective": "open grandchild", "handles": [child["handle"]]})
    grandchild_id = next(item["handle"] for item in second["navigation"] if item["kind"] == "child")
    grandchild = next(item for item in second["handles"] if item["handle"] == grandchild_id)

    result = tools.execute("read_text", {"objective": "read deep evidence", "handles": [grandchild["handle"]]})
    assert result["observations"]


def test_second_search_keeps_page_handle_but_expires_old_candidate_generation():
    class VisualResearch(FakeResearch):
        def node_descriptors(self, refs):
            return [{"doc_id": "doc_1", "node_id": ref["node_id"], "document_revision": REVISION, "summary": "Figure", "visual_items": [{"page": 2}]} for ref in refs]

    request = _request(document_type="pdf", page_count=2)
    context = ResearchContext.create(request)
    tools = TaskBoundTools(VisualResearch(), context, vision=True)
    first = tools.execute("search", {"objective": "find figure", "bm25_query": "figure", "semantic_query": "figure"})
    inspected = tools.execute("inspect", {"objective": "inspect figure", "handles": [first["handles"][0]["handle"]]})
    page = next(item for item in inspected["handles"] if item["kind"] == "page")["handle"]
    second = tools.execute("search", {"objective": "find deadline", "bm25_query": "deadline", "semantic_query": "deadline"})

    assert context.handles.has(page)
    assert not context.handles.has(first["handles"][0]["handle"])
    assert second["status"] == "progress"


def test_batch_partial_success_preserves_input_index_and_identity():
    class PartialResearch(FakeResearch):
        def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
            return {"node_hits": [self.list_hit("0001"), self.list_hit("0002")], "document_hits": [], "warnings": [], "visible_top_k": 2}

        def node_descriptors(self, refs):
            return [
                {"input_index": 0, "error": {"code": "node_missing", "message": "first missing", "retryable": False}},
                {"input_index": 1, "value": {"doc_id": "doc_1", "node_id": "0002", "document_revision": REVISION, "summary": "Second node"}},
            ]

    context = ResearchContext.create(_request())
    tools = TaskBoundTools(PartialResearch(), context)
    search = tools.execute("search", {"objective": "find nodes", "bm25_query": "nodes", "semantic_query": "nodes"})
    result = tools.execute("inspect", {"objective": "inspect candidates", "handles": [item["handle"] for item in search["handles"]]})

    assert result["warnings"][0]["input_index"] == 0
    node = next(item for item in result["handles"] if item["kind"] == "node")
    assert node["ref"]["node_id"] == "0002"
    assert not context.handles.has(search["handles"][0]["handle"])


def test_retryable_backend_failure_preserves_handle_and_allows_retry():
    class RetryResearch(FakeResearch):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def evidence_refs(self, node_refs):
            self.attempts += 1
            if self.attempts == 1:
                error = RuntimeError("temporary")
                error.code = "pageindex_unavailable"
                error.public_message = "temporary PageIndex failure"
                error.retryable = True
                raise error
            return super().evidence_refs(node_refs)

    research = RetryResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context)
    search = tools.execute("search", {"objective": "find", "bm25_query": "deadline", "semantic_query": "deadline"})
    handle = search["handles"][0]["handle"]
    first = tools.execute("read_text", {"objective": "read", "handles": [handle]})
    assert context.handles.has(handle)
    second = tools.execute("read_text", {"objective": "read", "handles": [handle]})

    assert first["error"]["retryable"] is True
    assert second["observations"]
    assert research.attempts == 2


def test_mixed_unknown_handle_does_not_consume_valid_handle_or_call_backend():
    research = FakeResearch()
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(research, context)
    search = tools.execute("search", {"objective": "find", "bm25_query": "deadline", "semantic_query": "deadline"})
    valid = search["handles"][0]["handle"]
    result = tools.execute("inspect", {"objective": "inspect", "handles": [valid, "h_unknown"]})

    assert result["error"]["code"] == "handle_invalid"
    assert context.handles.has(valid)
    assert research.calls == ["search"]


def test_long_line_range_returns_bounded_continuation_and_exact_coverage():
    context = ResearchContext.create(_request())
    tools = TaskBoundTools(FakeResearch(), context)
    result = tools.execute("read_text", {"objective": "read long section", "doc_id": "doc_1", "start_line": 1, "end_line": 400})

    assert result["status"] == "progress"
    assert len(result["observations"]) == 3
    continuation = result["continuation"]
    assert continuation["kind"] == "line_range"
    assert continuation["remaining"] == 1
    next_result = tools.execute("read_text", {"objective": "continue section", "handles": [continuation["handle"]]})
    assert next_result["observations"][0]["source_ref"]["start_line"] == 361


def _multi_scope_request() -> TurnRequest:
    return TurnRequest(
        turn_id="turn_multi",
        conversation_id="conv_multi",
        question="Which paper covers the method?",
        scope_doc_ids=["doc_1", "doc_2", "doc_3"],
        documents=[
            DocumentSummary(doc_id="doc_1", document_revision=REVISION, document_type="md", doc_name="one.md"),
            DocumentSummary(doc_id="doc_2", document_revision=REVISION, document_type="md", doc_name="two.md"),
            DocumentSummary(doc_id="doc_3", document_revision=REVISION, document_type="md", doc_name="three.md"),
        ],
    )


def test_search_doc_ids_null_omitted_and_full_list_send_the_frozen_scope():
    class ScopeResearch(FakeResearch):
        def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
            self.search_scopes.append(list(doc_ids))
            return {"node_hits": [self.list_hit()], "document_hits": [], "warnings": [], "visible_top_k": 1}

    research = ScopeResearch()
    context = ResearchContext.create(_multi_scope_request())
    tools = TaskBoundTools(research, context)

    tools.execute("search", {"objective": "full", "bm25_query": "method", "semantic_query": "method"})
    tools.execute("search", {"objective": "full null", "bm25_query": "method two", "semantic_query": "method two", "doc_ids": None})
    tools.execute("search", {"objective": "full list", "bm25_query": "method three", "semantic_query": "method three", "doc_ids": ["doc_3", "doc_1", "doc_2"]})

    assert research.search_scopes == [
        ["doc_1", "doc_2", "doc_3"],
        ["doc_1", "doc_2", "doc_3"],
        ["doc_1", "doc_2", "doc_3"],
    ]


def test_search_doc_ids_subset_is_normalized_to_scope_order():
    class ScopeResearch(FakeResearch):
        def search(self, bm25_query, semantic_query, doc_ids, *, levels=None, top_k=20):
            self.search_scopes.append(list(doc_ids))
            return {"node_hits": [self.list_hit()], "document_hits": [], "warnings": [], "visible_top_k": 1}

    research = ScopeResearch()
    context = ResearchContext.create(_multi_scope_request())
    tools = TaskBoundTools(research, context)

    tools.execute("search", {"objective": "subset", "bm25_query": "method", "semantic_query": "method", "doc_ids": ["doc_3", "doc_1"]})

    assert research.search_scopes == [["doc_1", "doc_3"]]


@pytest.mark.parametrize(
    "doc_ids",
    [
        [],
        ["doc_1", "doc_1"],
        ["doc_workspace_other"],
        ["doc_1", "doc_workspace_other"],
        ["doc_1", 42],
        "doc_1",
    ],
)
def test_search_invalid_doc_ids_never_calls_backend(doc_ids):
    research = FakeResearch()
    context = ResearchContext.create(_multi_scope_request())
    tools = TaskBoundTools(research, context)

    result = tools.execute(
        "search",
        {"objective": "invalid", "bm25_query": "method", "semantic_query": "method", "doc_ids": doc_ids},
    )

    assert result["error"]["code"] == "invalid_model_output"
    assert result["error"]["retryable"] is True
    assert research.calls == []
    assert result["error"]["details"]["allowed_values"]["doc_ids"] == [
        "doc_1",
        "doc_2",
        "doc_3",
    ]


def test_search_dedup_key_includes_query_pair_and_effective_subset():
    research = FakeResearch()
    context = ResearchContext.create(_multi_scope_request())
    tools = TaskBoundTools(research, context, formal=True)

    first = tools.execute("search", {"objective": "subset", "bm25_query": "method", "semantic_query": "method", "doc_ids": ["doc_1"]})
    repeated = tools.execute("search", {"objective": "same subset", "bm25_query": "method", "semantic_query": "method", "doc_ids": ["doc_1"]})
    different = tools.execute("search", {"objective": "different subset", "bm25_query": "method", "semantic_query": "method", "doc_ids": ["doc_1", "doc_2"]})
    different_bm25 = tools.execute("search", {"objective": "different bm25", "bm25_query": "method two", "semantic_query": "method", "doc_ids": ["doc_1"]})
    different_semantic = tools.execute("search", {"objective": "different semantic", "bm25_query": "method", "semantic_query": "method two", "doc_ids": ["doc_1"]})

    assert first["status"] == "progress"
    assert repeated["status"] == "no_match"
    assert repeated["result_set_id"] == first["result_set_id"]
    assert different["status"] == "progress"
    assert different["result_set_id"] != first["result_set_id"]
    assert different_bm25["status"] == "progress"
    assert different_bm25["result_set_id"] not in {first["result_set_id"], different["result_set_id"]}
    assert different_semantic["status"] == "progress"
    assert different_semantic["result_set_id"] not in {first["result_set_id"], different["result_set_id"], different_bm25["result_set_id"]}
    assert len(research.search_scopes) == 4


def test_search_repair_details_only_expose_frozen_scope_ids():
    research = FakeResearch()
    context = ResearchContext.create(_multi_scope_request())
    tools = TaskBoundTools(research, context)

    result = tools.execute(
        "search",
        {"objective": "leak probe", "bm25_query": "method", "semantic_query": "method", "doc_ids": ["doc_workspace_other"]},
    )

    assert result["error"]["details"]["allowed_values"]["doc_ids"] == ["doc_1", "doc_2", "doc_3"]
    assert "doc_workspace_other" not in str(result)
    assert result["error"]["details"]["retry_instruction"].startswith("Call search again with doc_ids=null")

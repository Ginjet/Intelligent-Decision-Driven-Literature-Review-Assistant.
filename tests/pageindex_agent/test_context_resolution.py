from __future__ import annotations

import pytest

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.domain import (
    DocumentSummary,
    RecentTurn,
    ResolvedTurnContext,
    TurnRequest,
    TurnResult,
)
from pageindex_agent.research.state import ResearchContext, ResearchContractError
from pageindex_agent.research.tools import ResearchTools

from conftest import make_repository, make_runtime


REVISION = "sha256:" + "a" * 64


def _documents() -> list[DocumentSummary]:
    return [
        DocumentSummary(
            doc_id="doc_dec",
            document_revision=REVISION,
            document_type="pdf",
            doc_name="P01_Deep_Embedded_Clustering.pdf",
        ),
        DocumentSummary(
            doc_id="doc_sdcn",
            document_revision=REVISION,
            document_type="pdf",
            doc_name="P06_Structural_Deep_Clustering_Network.pdf",
        ),
        DocumentSummary(
            doc_id="doc_asil",
            document_revision=REVISION,
            document_type="pdf",
            doc_name="ASIL.pdf",
        ),
    ]


def _legacy_single_focus() -> ResolvedTurnContext:
    return ResolvedTurnContext(
        dialogue_act="correction",
        resolved_question="SDCN：主要实验结果表",
        active_document_ids=["doc_sdcn"],
        active_topic="主要实验结果表",
        antecedent_turn_id="turn_previous",
        replaced_topic="主要实验图",
        confidence=0.98,
    )


def _request(*, with_legacy_context: bool = True) -> TurnRequest:
    return TurnRequest(
        turn_id="turn_search",
        conversation_id="conv_search",
        question="我说的是主要实验结果表",
        scope_doc_ids=["doc_dec", "doc_sdcn", "doc_asil"],
        documents=_documents(),
        resolved_context=_legacy_single_focus() if with_legacy_context else None,
    )


class CaptureSearchView:
    def __init__(self):
        self.scopes: list[list[str]] = []
        self.calls = 0

    def search(self, bm25_query, semantic_query, doc_ids, **kwargs):
        self.calls += 1
        self.scopes.append(list(doc_ids))
        return {
            "visible_top_k": 0,
            "document_hits": [],
            "node_hits": [],
            "warnings": [],
        }


def test_legacy_resolved_context_never_contracts_the_frozen_scope():
    context = ResearchContext.create(_request())

    assert context.scope_document_ids == ["doc_dec", "doc_sdcn", "doc_asil"]
    assert context.active_document_ids == context.scope_document_ids
    assert context.refs.scope_doc_ids == set(context.scope_document_ids)

    view = CaptureSearchView()
    tools = ResearchTools(view, context)
    tools.search(
        {
            "objective": "定位主要实验结果表",
            "bm25_query": "主要实验结果表",
            "semantic_query": "主要实验结果表",
        }
    )

    assert view.calls == 1
    assert view.scopes == [["doc_dec", "doc_sdcn", "doc_asil"]]


def test_all_natural_locators_still_accept_the_full_frozen_scope():
    context = ResearchContext.create(_request())
    tools = ResearchTools(CaptureSearchView(), context)

    for doc_id in context.scope_document_ids:
        assert tools._doc_id({"doc_id": doc_id}) == doc_id

    with pytest.raises(ResearchContractError, match="outside the frozen document scope"):
        tools._doc_id({"doc_id": "doc_workspace_extra"})


def test_legacy_resolved_context_round_trips_as_old_history_diagnostics():
    legacy = _legacy_single_focus()
    as_json = legacy.model_dump(mode="json")
    restored = ResolvedTurnContext.model_validate(as_json)
    assert restored == legacy

    history = RecentTurn(
        turn_id="turn_sdcn",
        user_content="SDCN 实验图在第几页？",
        assistant_content="第 8 页。",
        resolved_context=legacy,
    )
    request = _request(with_legacy_context=False)
    request = request.model_copy(
        update={"recent_turns": [history], "public_history": [history]}
    )
    projected = ResearchContext.create(request).model_context()
    assert projected["current_turn"]["resolved_context"] is None
    assert projected["conversation_history"]["turns"][0]["resolved_context"] == as_json


def test_application_stops_calling_a_pre_research_resolver_and_persists_nothing(tmp_path):
    documents = _documents()

    class Management:
        def list_documents(self):
            return list(documents)

        def list_document_refs(self):
            return [
                {
                    "doc_id": item.doc_id,
                    "document_revision": item.document_revision,
                }
                for item in documents
            ]

        def descriptors(self, refs):
            by_id = {item.doc_id: item for item in documents}
            return [by_id[item["doc_id"]] for item in refs]

    class Runner:
        def __init__(self):
            self.requests = []

        def run(self, request, progress=None):
            self.requests.append(request)
            return TurnResult(outcome="answered", assistant_content="answer")

    repository = make_repository(tmp_path)
    runner = Runner()
    application = AgentApplicationService(
        repository,
        Management(),
        runner,
        make_runtime(),
    )
    try:
        conversation = application.create_conversation("SDCN")
        application.set_scope(
            conversation.conversation_id,
            ["doc_dec", "doc_sdcn", "doc_asil"],
        )
        application.submit_turn(
            conversation.conversation_id,
            "SDCN 中的主要实验图在第几页？",
        )
        application.submit_turn(
            conversation.conversation_id,
            "我说的是主要实验结果表",
        )

        first = runner.requests[0]
        second = runner.requests[1]
        assert first.resolved_context is None
        assert second.resolved_context is None
        assert second.scope_doc_ids == ["doc_dec", "doc_sdcn", "doc_asil"]
        stored = repository.get_turn(second.turn_id)
        assert stored.resolved_context is None
    finally:
        repository.close()


__all__ = ["_documents", "_request"]

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pageindex_agent.application import AgentApplicationService
from pageindex_agent.config import ModelProfile
from pageindex_agent.context_resolution import (
    CONTEXT_RESOLUTION_SCHEMA,
    fallback_resolve_context,
    validate_resolved_context,
)
from pageindex_agent.domain import (
    DocumentSummary,
    RecentTurn,
    ResolvedTurnContext,
    TurnRequest,
    TurnResult,
)
from pageindex_agent.research.state import ResearchContext
from pageindex_agent.research.tools import ResearchTools
from pageindex_agent.infrastructure.model_adapter import ModelAdapter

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


def _sdcn_history() -> list[RecentTurn]:
    return [
        RecentTurn(
            turn_id="turn_sdcn",
            user_message_id="msg_user_sdcn",
            assistant_message_id="msg_assistant_sdcn",
            user_content="SDCN 中的主要实验图在第几页？",
            assistant_content="主要实验图位于第 8 页。",
            resolved_context=ResolvedTurnContext(
                dialogue_act="new_topic",
                resolved_question="SDCN 中的主要实验图在第几页？",
                active_document_ids=["doc_sdcn"],
                active_topic="主要实验图",
                confidence=1.0,
            ),
        )
    ]


def test_correction_inherits_one_recent_document_without_broadening_scope():
    resolved = fallback_resolve_context(
        "我说的是主要实验结果表",
        _documents(),
        _sdcn_history(),
    )

    assert resolved.dialogue_act == "correction"
    assert resolved.active_document_ids == ["doc_sdcn"]
    assert resolved.active_topic == "主要实验结果表"
    assert resolved.antecedent_turn_id == "turn_sdcn"
    assert resolved.replaced_topic == "主要实验图"
    assert resolved.ambiguity is None


def test_filename_acronym_is_an_explicit_document_reference():
    resolved = fallback_resolve_context(
        "SDCN 的核心创新是什么？",
        _documents(),
        [],
    )

    assert resolved.active_document_ids == ["doc_sdcn"]
    assert resolved.confidence == 1.0


def test_model_resolution_cannot_broaden_a_singular_correction():
    fallback = fallback_resolve_context(
        "我说的是主要实验结果表",
        _documents(),
        _sdcn_history(),
    )
    candidate = fallback.model_copy(
        update={"active_document_ids": ["doc_dec", "doc_sdcn", "doc_asil"]}
    )

    with pytest.raises(ValueError, match="broadened"):
        validate_resolved_context(
            candidate,
            question="我说的是主要实验结果表",
            documents=_documents(),
            history=_sdcn_history(),
            fallback=fallback,
        )


def test_context_resolution_schema_is_strict_for_every_object():
    assert CONTEXT_RESOLUTION_SCHEMA["type"] == "object"
    assert CONTEXT_RESOLUTION_SCHEMA["additionalProperties"] is False
    assert set(CONTEXT_RESOLUTION_SCHEMA["required"]) == set(
        CONTEXT_RESOLUTION_SCHEMA["properties"]
    )
    ambiguity = CONTEXT_RESOLUTION_SCHEMA["properties"]["ambiguity"]["anyOf"][0]
    assert ambiguity["type"] == "object"
    assert ambiguity["additionalProperties"] is False
    assert set(ambiguity["required"]) == set(ambiguity["properties"])


def test_application_carries_sdcn_focus_into_correction_turn(tmp_path):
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
    resolver_calls = []

    def context_resolver(**kwargs):
        resolver_calls.append(kwargs)
        raise AssertionError("high-confidence references should not call the model")

    application = AgentApplicationService(
        repository,
        Management(),
        runner,
        make_runtime(),
        context_resolver=context_resolver,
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

        second = runner.requests[1]
        assert second.resolved_context is not None
        assert second.resolved_context.active_document_ids == ["doc_sdcn"]
        assert second.public_history[0].resolved_context is not None
        assert second.public_history[0].resolved_context.active_document_ids == [
            "doc_sdcn"
        ]
        assert resolver_calls == []
    finally:
        repository.close()


def test_search_uses_active_documents_instead_of_full_permission_scope():
    documents = _documents()
    request = TurnRequest(
        turn_id="turn_search",
        conversation_id="conv_search",
        question="我说的是主要实验结果表",
        scope_doc_ids=["doc_dec", "doc_sdcn", "doc_asil"],
        documents=documents,
        resolved_context=ResolvedTurnContext(
            dialogue_act="correction",
            resolved_question="SDCN：主要实验结果表",
            active_document_ids=["doc_sdcn"],
            active_topic="主要实验结果表",
            antecedent_turn_id="turn_previous",
            replaced_topic="主要实验图",
            confidence=0.98,
        ),
    )

    class SearchView:
        def __init__(self):
            self.scopes = []

        def search(self, query, doc_ids, **kwargs):
            self.scopes.append(list(doc_ids))
            return {
                "visible_top_k": 0,
                "document_hits": [],
                "node_hits": [],
                "warnings": [],
            }

    view = SearchView()
    tools = ResearchTools(view, ResearchContext.create(request))
    tools.search({"objective": "定位主要实验结果表", "query": "主要实验结果表"})

    assert view.scopes == [["doc_sdcn"]]


def test_model_context_resolver_uses_strict_object_and_stable_cache_key():
    resolved = fallback_resolve_context(
        "SDCN 的核心创新是什么？",
        _documents(),
        [],
    )

    class Responses:
        def __init__(self):
            self.requests = []

        def create(self, **kwargs):
            self.requests.append(kwargs)
            return SimpleNamespace(
                id="resp_context",
                status="completed",
                output_text=json.dumps(resolved.model_dump(mode="json"), ensure_ascii=False),
                output=[],
                usage=SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15),
            )

    responses = Responses()
    adapter = ModelAdapter(
        ModelProfile(
            provider="openai",
            model="model",
            cache_mode="openai_explicit",
        ),
        "key",
        client=SimpleNamespace(responses=responses),
        retry_attempts=0,
    )
    result = adapter.resolve_context(
        conversation_id="conv_context",
        question="SDCN 的核心创新是什么？",
        documents=_documents(),
        history=[],
    )

    request = responses.requests[0]
    assert result == resolved
    assert request["text"]["format"]["type"] == "json_schema"
    assert request["text"]["format"]["strict"] is True
    assert request["prompt_cache_key"].startswith("context-resolution.v1:")

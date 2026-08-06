from __future__ import annotations

import pytest

from pageindex_agent.context_resolution import (
    CONTEXT_RESOLUTION_SCHEMA,
    fallback_resolve_context,
    validate_resolved_context,
)
from pageindex_agent.domain import (
    DocumentSummary,
    RecentTurn,
    ResolvedTurnContext,
)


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

from __future__ import annotations

import pytest

from index_tree.infrastructure.search.reranker import (
    RerankerInputError,
    _project_node_passage,
)


def test_node_without_summary_uses_visual_summary_fallback() -> None:
    document = {"doc_name": "manual", "doc_description": ""}
    node = {
        "summary": "",
        "embedding_text": "",
        "visual_summary": "Includes Image 1 on page 3",
        "title_path": [],
        "title": "",
    }

    passage = _project_node_passage(document, node)

    assert "Includes Image 1 on page 3" in passage


def test_node_without_summary_uses_title_fallback() -> None:
    document = {"doc_name": "manual", "doc_description": ""}
    node = {
        "summary": "",
        "embedding_text": "",
        "visual_summary": "",
        "title_path": ["Chapter 1"],
        "title": "Introduction",
    }

    passage = _project_node_passage(document, node)

    assert "Chapter 1" in passage
    assert "Introduction" in passage


def test_node_without_any_fallback_raises() -> None:
    document = {"doc_name": "manual", "doc_description": ""}
    node = {
        "summary": "",
        "embedding_text": "",
        "visual_summary": "",
        "title_path": [],
        "title": "",
    }

    with pytest.raises(RerankerInputError, match="embedding_text as a fallback"):
        _project_node_passage(document, node)

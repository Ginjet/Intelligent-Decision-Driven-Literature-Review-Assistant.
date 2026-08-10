from __future__ import annotations

import pytest
from pydantic import ValidationError

from pageindex_agent.research.contracts import SearchArguments


def _payload(**overrides) -> dict:
    values = {
        "objective": "find the approval",
        "bm25_query": "RAVEN-731 written approval",
        "semantic_query": "Who must approve an emergency rollback?",
        "evidence_task_ids": ["et_001"],
    }
    values.update(overrides)
    return values


def test_search_arguments_trim_and_accept_identical_queries():
    arguments = SearchArguments.model_validate(
        _payload(
            bm25_query="  RAVEN-731 written approval  ",
            semantic_query="  RAVEN-731 written approval  ",
        )
    )

    assert arguments.bm25_query == "RAVEN-731 written approval"
    assert arguments.semantic_query == "RAVEN-731 written approval"


@pytest.mark.parametrize(
    "overrides",
    [
        {"bm25_query": ""},
        {"bm25_query": "   "},
        {"semantic_query": ""},
        {"semantic_query": "   "},
        {"bm25_query": "x" * 1001},
        {"semantic_query": "x" * 1001},
        {"bm25_query": 42},
        {"bm25_query": None},
    ],
)
def test_search_arguments_reject_invalid_queries(overrides):
    with pytest.raises(ValidationError):
        SearchArguments.model_validate(_payload(**overrides))


def test_search_arguments_never_accept_legacy_query_field():
    with pytest.raises(ValidationError):
        SearchArguments.model_validate(_payload(query="old"))

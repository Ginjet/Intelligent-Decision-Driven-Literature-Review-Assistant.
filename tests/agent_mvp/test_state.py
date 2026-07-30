import pytest
from pydantic import ValidationError

from examples.react_agent.contracts import NodeRef, QueryPlan
from examples.react_agent.state import (
    AgentRunState,
    CandidatePool,
    RefRegistry,
    progress_snapshot,
)


def test_query_plan_requires_aspects_and_preserves_terms() -> None:
    plan = QueryPlan(
        standalone_query="比较 A 和 B",
        required_aspects=["A", "B"],
        preserved_terms=["A", "B"],
        subqueries=["A 的条件", "B 的条件"],
        lexical_sensitive=False,
        visual_intent=False,
    )
    assert plan.required_aspects == ["A", "B"]


def test_query_plan_rejects_empty_query() -> None:
    with pytest.raises(ValidationError):
        QueryPlan(standalone_query="", required_aspects=["answer"])


def test_candidate_pool_returns_next_unseen_window() -> None:
    pool = CandidatePool(
        pool_id="pool_001",
        query="question",
        purpose="primary",
        node_hits=[
            {"rank": rank, "node_id": f"n{rank}"} for rank in range(1, 13)
        ],
    )
    assert [item["rank"] for item in pool.take_next(5)] == [1, 2, 3, 4, 5]
    assert [item["rank"] for item in pool.take_next(5)] == [6, 7, 8, 9, 10]
    assert [item["rank"] for item in pool.take_next(5)] == [11, 12]


def test_ref_registry_rejects_unreturned_node_ref() -> None:
    registry = RefRegistry()
    ref = NodeRef(
        doc_id="doc-a",
        node_id="n1",
        document_revision="sha256:" + "a" * 64,
    )
    with pytest.raises(ValueError, match="not registered"):
        registry.require_node(ref)


def test_ref_registry_invalidates_only_stale_revision() -> None:
    registry = RefRegistry()
    old = NodeRef(
        doc_id="doc-a",
        node_id="n1",
        document_revision="sha256:" + "a" * 64,
    )
    current = NodeRef(
        doc_id="doc-a",
        node_id="n2",
        document_revision="sha256:" + "b" * 64,
    )
    registry.add_node(old)
    registry.add_node(current)

    registry.invalidate_document(old.doc_id, old.document_revision)

    assert (old.doc_id, old.document_revision, old.node_id) not in registry.nodes
    assert (
        current.doc_id,
        current.document_revision,
        current.node_id,
    ) in registry.nodes


def test_progress_snapshot_tracks_pool_and_evidence_counts() -> None:
    state = AgentRunState(run_id="run_001", original_question="question")
    state.candidate_pools["pool_001"] = CandidatePool(
        pool_id="pool_001",
        query="question",
        purpose="primary",
        node_hits=[{"node_id": "n1"}],
    )
    before = progress_snapshot(state)
    state.candidate_pools["pool_001"].take_next(1)
    state.observations.add({"kind": "text", "text": "evidence"})
    after = progress_snapshot(state)

    assert before != after
    assert after.pool_cursors == (("pool_001", 1),)
    assert after.observation_count == 1

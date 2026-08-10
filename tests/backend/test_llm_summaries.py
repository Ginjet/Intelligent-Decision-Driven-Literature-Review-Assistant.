from __future__ import annotations

import asyncio

import index_tree.infrastructure.llm as llm_module


def test_empty_parent_uses_child_summary(monkeypatch) -> None:
    prompts = []

    async def fake_completion(_model, prompt, **_kwargs):
        prompts.append(prompt)
        return "parent summary"

    monkeypatch.setattr(llm_module, "llm_acompletion", fake_completion)
    node = {
        "node_id": "parent",
        "title": "Parent",
        "text": "",
        "nodes": [
            {
                "title": "Child",
                "text": "child text",
                "summary": "child summary",
            }
        ],
    }

    result = asyncio.run(llm_module.generate_node_summary(node, model="test-model"))

    assert result == "parent summary"
    assert "Child: child summary" in prompts[0]
    assert "child text" not in prompts[0]


def test_empty_leaf_uses_title(monkeypatch) -> None:
    prompts = []

    async def fake_completion(_model, prompt, **_kwargs):
        prompts.append(prompt)
        return "leaf summary"

    monkeypatch.setattr(llm_module, "llm_acompletion", fake_completion)

    result = asyncio.run(
        llm_module.generate_node_summary(
            {"node_id": "leaf", "title": "References", "text": ""},
            model="test-model",
        )
    )

    assert result == "leaf summary"
    assert "Partial Document Text: References" in prompts[0]


def test_summary_generation_limits_concurrent_requests(monkeypatch) -> None:
    nodes = [
        {"node_id": f"node_{index}", "title": f"Section {index}", "text": "text"}
        for index in range(llm_module._MAX_CONCURRENT_NODE_SUMMARIES * 2 + 1)
    ]
    active = 0
    maximum = 0

    async def fake_summary(node, model=None):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        return f"summary for {node['node_id']}"

    monkeypatch.setattr(llm_module, "structure_to_list", lambda _structure: nodes)
    monkeypatch.setattr(llm_module, "generate_node_summary", fake_summary)

    result = asyncio.run(llm_module.generate_summaries_for_structure([], model="test"))

    assert result == []
    assert maximum == llm_module._MAX_CONCURRENT_NODE_SUMMARIES
    assert [node["summary"] for node in nodes] == [
        f"summary for {node['node_id']}" for node in nodes
    ]


def test_empty_nodes_are_skipped_during_summary_generation(monkeypatch) -> None:
    called = []

    async def fake_summary(node, model=None):
        called.append(node["node_id"])
        return f"summary for {node['node_id']}"

    monkeypatch.setattr(llm_module, "generate_node_summary", fake_summary)
    nodes = [
        {"node_id": "0000", "title": "Section", "text": "content"},
        {"node_id": "0001", "title": "", "text": ""},
        {"node_id": "0002", "title": "Leaf", "text": ""},
    ]

    result = asyncio.run(llm_module.generate_summaries_for_structure(nodes, model="test"))

    assert result == nodes
    assert called == ["0000", "0002"]
    assert nodes[0]["summary"] == "summary for 0000"
    assert "summary" not in nodes[1]
    assert nodes[2]["summary"] == "summary for 0002"

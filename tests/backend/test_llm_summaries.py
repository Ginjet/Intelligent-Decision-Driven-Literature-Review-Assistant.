from __future__ import annotations

import asyncio

import index_tree.infrastructure.llm as llm_module


def test_empty_parent_uses_child_summary(monkeypatch) -> None:
    prompts = []

    async def fake_completion(_model, prompt):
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

    async def fake_completion(_model, prompt):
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

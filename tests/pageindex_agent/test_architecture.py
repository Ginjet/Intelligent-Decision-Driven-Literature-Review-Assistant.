from __future__ import annotations

import ast
from pathlib import Path


def test_formal_agent_does_not_import_reference_or_backend():
    root = Path(__file__).parents[2] / "pageindex_agent"
    forbidden = {"index_tree", "examples.react_agent", "reference.agent"}
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
        assert not any(value == item or value.startswith(item + ".") for value in imports for item in forbidden), path

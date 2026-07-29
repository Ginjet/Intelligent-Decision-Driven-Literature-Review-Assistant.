from __future__ import annotations

import copy
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any


TreeNode = dict[str, Any]
Tree = list[TreeNode]


def walk_nodes(structure: object) -> Iterator[TreeNode]:
    """Yield tree nodes depth-first without copying or mutating them."""
    if isinstance(structure, Mapping):
        yield structure  # type: ignore[misc]
        children = structure.get("nodes")
        if children is not None:
            yield from walk_nodes(children)
    elif isinstance(structure, Sequence) and not isinstance(
        structure, (str, bytes, bytearray)
    ):
        for item in structure:
            yield from walk_nodes(item)


def structure_to_list(structure: object) -> list[TreeNode]:
    """Return references to all nodes in depth-first order."""
    return list(walk_nodes(structure))


flatten_tree = structure_to_list


def write_node_id(data: object, node_id: int = 0) -> int:
    """Assign stable zero-padded IDs in depth-first order and return the next ID."""
    if isinstance(node_id, bool) or not isinstance(node_id, int) or node_id < 0:
        raise ValueError("node_id must be a non-negative integer")
    for node in walk_nodes(data):
        node["node_id"] = str(node_id).zfill(4)
        node_id += 1
    return node_id


def get_nodes(structure: object) -> list[TreeNode]:
    """Return deep-copied nodes with child collections removed."""
    nodes = []
    for node in walk_nodes(structure):
        projected = copy.deepcopy(dict(node))
        projected.pop("nodes", None)
        nodes.append(projected)
    return nodes


def get_leaf_nodes(structure: object) -> list[TreeNode]:
    """Return deep-copied leaf nodes with no child collection."""
    leaves = []
    for node in walk_nodes(structure):
        if node.get("nodes"):
            continue
        projected = copy.deepcopy(dict(node))
        projected.pop("nodes", None)
        leaves.append(projected)
    return leaves


def find_node(structure: object, node_id: str) -> TreeNode | None:
    if not isinstance(node_id, str) or not node_id:
        return None
    return next(
        (node for node in walk_nodes(structure) if node.get("node_id") == node_id),
        None,
    )


def is_leaf_node(structure: object, node_id: str) -> bool:
    node = find_node(structure, node_id)
    return node is not None and not node.get("nodes")


def get_last_node(structure: Sequence[TreeNode]) -> TreeNode:
    return structure[-1]


def create_node_mapping(tree: object) -> dict[str, TreeNode]:
    """Map non-empty node IDs to their original tree nodes."""
    mapping: dict[str, TreeNode] = {}
    for node in walk_nodes(tree):
        node_id = node.get("node_id")
        if isinstance(node_id, str) and node_id:
            mapping[node_id] = node
    return mapping


def list_to_tree(data: Iterable[Mapping[str, Any]]) -> Tree:
    """Convert flat dotted structure codes (for example ``1.2``) to a tree."""
    source = list(data)
    nodes: dict[str, TreeNode] = {}
    order: list[str] = []
    for index, item in enumerate(source):
        structure = item.get("structure")
        key = str(structure) if structure is not None else f"__root_{index}"
        if key in nodes:
            raise ValueError(f"duplicate structure identifier: {key}")
        nodes[key] = {
            "title": item.get("title"),
            "start_index": item.get("start_index"),
            "end_index": item.get("end_index"),
            "nodes": [],
        }
        order.append(key)

    roots: Tree = []
    for key in order:
        parent_key = key.rpartition(".")[0] or None
        if parent_key is not None and parent_key in nodes:
            nodes[parent_key]["nodes"].append(nodes[key])
        else:
            roots.append(nodes[key])

    for node in reversed(list(walk_nodes(roots))):
        if not node["nodes"]:
            node.pop("nodes")
    return roots


def add_preface_if_needed(data: Tree) -> Tree:
    if data and data[0].get("physical_index") not in (None, 1):
        physical_index = data[0].get("physical_index")
        if isinstance(physical_index, int) and physical_index > 1:
            data.insert(
                0,
                {
                    "structure": "0",
                    "title": "Preface",
                    "physical_index": 1,
                },
            )
    return data


def post_processing(structure: list[TreeNode], end_physical_index: int) -> Tree:
    for index, item in enumerate(structure):
        item["start_index"] = item.get("physical_index")
        if index == len(structure) - 1:
            item["end_index"] = end_physical_index
            continue
        next_item = structure[index + 1]
        next_index = next_item["physical_index"]
        item["end_index"] = (
            next_index - 1 if next_item.get("appear_start") == "yes" else next_index
        )
    return list_to_tree(structure)


def clean_structure_post(data: object) -> object:
    for node in walk_nodes(data):
        node.pop("page_number", None)
        node.pop("start_index", None)
        node.pop("end_index", None)
    return data


def remove_fields(data: object, fields: Iterable[str] = ("text",)) -> object:
    removed = set(fields)
    if isinstance(data, Mapping):
        return {
            key: remove_fields(value, removed)
            for key, value in data.items()
            if key not in removed
        }
    if isinstance(data, list):
        return [remove_fields(item, removed) for item in data]
    return data


def remove_structure_text(data: object) -> object:
    for node in walk_nodes(data):
        node.pop("text", None)
    return data


def convert_physical_index_to_int(data: object) -> object:
    def convert(value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = value.strip()
        if normalized.startswith("<physical_index_") and normalized.endswith(">"):
            normalized = normalized.removesuffix(">").removeprefix(
                "<physical_index_"
            )
        elif normalized.startswith("physical_index_"):
            normalized = normalized.removeprefix("physical_index_")
        else:
            return value
        try:
            return int(normalized.strip())
        except ValueError:
            return None

    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "physical_index" in item:
                item["physical_index"] = convert(item["physical_index"])
        return data
    return convert(data)


def convert_page_to_int(data: list[TreeNode]) -> list[TreeNode]:
    for item in data:
        if "page" in item and isinstance(item["page"], str):
            try:
                item["page"] = int(item["page"])
            except ValueError:
                pass
    return data


def create_clean_structure_for_description(structure: object) -> object:
    if isinstance(structure, Mapping):
        projected = {
            key: structure[key]
            for key in ("title", "node_id", "summary", "prefix_summary")
            if key in structure
        }
        children = structure.get("nodes")
        if children:
            projected["nodes"] = create_clean_structure_for_description(children)
        return projected
    if isinstance(structure, list):
        return [create_clean_structure_for_description(item) for item in structure]
    return structure


def reorder_dict(data: Mapping[str, Any], key_order: Sequence[str]) -> TreeNode:
    if not key_order:
        return dict(data)
    return {key: data[key] for key in key_order if key in data}


def format_structure(structure: object, order: Sequence[str] | None = None) -> object:
    if not order:
        return structure
    if isinstance(structure, dict):
        if "nodes" in structure:
            structure["nodes"] = format_structure(structure["nodes"], order)
        if not structure.get("nodes"):
            structure.pop("nodes", None)
        return reorder_dict(structure, order)
    if isinstance(structure, list):
        return [format_structure(item, order) for item in structure]
    return structure


def estimate_json_tokens(value: object) -> int:
    """Conservatively estimate JSON tokens using the established 4-byte rule."""
    payload_size = len(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    )
    return max(1, (payload_size + 3) // 4)


def project_tree_to_budget(
    tree: Sequence[Mapping[str, Any]],
    token_budget: int,
    *,
    envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a complete tree only when its serialized response fits the budget."""
    if isinstance(token_budget, bool) or not isinstance(token_budget, int) or token_budget < 1:
        raise ValueError("token_budget must be a positive integer")
    result = dict(envelope or {})
    result.update({"requires_navigation": False, "tree": copy.deepcopy(list(tree))})
    estimate = 0
    for _ in range(8):
        result["estimated_tokens"] = estimate
        updated = estimate_json_tokens(result)
        if updated == estimate:
            break
        estimate = updated
    result["estimated_tokens"] = estimate
    if estimate <= token_budget:
        return result
    result.pop("tree", None)
    result["requires_navigation"] = True
    return result


__all__ = [
    "Tree",
    "TreeNode",
    "add_preface_if_needed",
    "clean_structure_post",
    "convert_page_to_int",
    "convert_physical_index_to_int",
    "create_clean_structure_for_description",
    "create_node_mapping",
    "estimate_json_tokens",
    "find_node",
    "flatten_tree",
    "format_structure",
    "get_last_node",
    "get_leaf_nodes",
    "get_nodes",
    "is_leaf_node",
    "list_to_tree",
    "post_processing",
    "project_tree_to_budget",
    "remove_fields",
    "remove_structure_text",
    "reorder_dict",
    "structure_to_list",
    "walk_nodes",
    "write_node_id",
]

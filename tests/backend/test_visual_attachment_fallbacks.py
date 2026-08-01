from __future__ import annotations

from index_tree.infrastructure.parsing.visuals import (
    attach_visual_evidence,
    clear_attachment_modes,
)
from index_tree.infrastructure.parsing.mineru_tree import MinerUBlock, build_mineru_tree


def _visual(visual_id: str, page: int = 7, bbox=None) -> dict:
    return {
        "visual_id": visual_id,
        "type": "image",
        "page": page,
        "caption": "",
        "bbox": bbox or [10, 100, 100, 180],
    }


def test_unique_page_fallback_selects_deepest_node_without_geometry() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 9,
            "nodes": [
                {
                    "node_id": "child",
                    "start_index": 7,
                    "end_index": 7,
                },
            ],
        }
    ]
    visual = _visual("v-child")
    visual.pop("bbox")

    result = attach_visual_evidence(
        structure,
        [visual],
        page_count=9,
        include_extended_diagnostics=True,
    )

    child = structure[0]["nodes"][0]
    assert [item["visual_id"] for item in child["visual_refs"]] == ["v-child"]
    assert child["visual_refs"][0]["attachment_mode"] == "page_fallback"
    assert result.diagnostics["page_fallback_visual_ref_count"] == 1
    assert result.diagnostics["unique_page_fallback_visual_ref_count"] == 1
    assert result.diagnostics["common_ancestor_visual_ref_count"] == 0
    assert result.diagnostics["ambiguous_page_visual_ref_count"] == 0

    clear_attachment_modes(structure)
    assert "attachment_mode" not in structure[0]["nodes"][0]["visual_refs"][0]


def test_ambiguous_sibling_page_fallback_uses_common_parent() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 7,
            "nodes": [
                {"node_id": "left", "start_index": 7, "end_index": 7},
                {"node_id": "right", "start_index": 7, "end_index": 7},
            ],
        }
    ]

    result = attach_visual_evidence(
        structure,
        [_visual("v-ambiguous", bbox=[10, 100, 100, 180])],
        page_count=7,
        include_extended_diagnostics=True,
    )

    assert [item["visual_id"] for item in structure[0]["visual_refs"]] == [
        "v-ambiguous"
    ]
    assert "visual_refs" not in structure[0]["nodes"][0]
    assert "visual_refs" not in structure[0]["nodes"][1]
    assert result.diagnostics["common_ancestor_visual_ref_count"] == 1
    assert result.diagnostics["ambiguous_page_visual_ref_count"] == 1
    assert structure[0]["visual_refs"][0]["attachment_mode"] == "common_ancestor"
    clear_attachment_modes(structure)
    assert "attachment_mode" not in structure[0]["visual_refs"][0]


def test_three_sibling_candidates_use_one_common_parent() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 7,
            "nodes": [
                {"node_id": "left", "start_index": 7, "end_index": 7},
                {"node_id": "middle", "start_index": 7, "end_index": 7},
                {"node_id": "right", "start_index": 7, "end_index": 7},
            ],
        }
    ]

    result = attach_visual_evidence(
        structure,
        [_visual("v-three")],
        page_count=7,
        include_extended_diagnostics=True,
    )

    assert [ref["visual_id"] for ref in structure[0]["visual_refs"]] == ["v-three"]
    assert all("visual_refs" not in child for child in structure[0]["nodes"])
    assert result.diagnostics["common_ancestor_visual_ref_count"] == 1
    assert result.diagnostics["ambiguous_page_visual_ref_count"] == 1


def test_nested_sibling_candidates_use_nearest_common_ancestor() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 7,
            "nodes": [
                {
                    "node_id": "left-parent",
                    "start_index": 1,
                    "end_index": 7,
                    "nodes": [
                        {"node_id": "left-leaf", "start_index": 7, "end_index": 7}
                    ],
                },
                {
                    "node_id": "right-parent",
                    "start_index": 1,
                    "end_index": 7,
                    "nodes": [
                        {"node_id": "right-leaf", "start_index": 7, "end_index": 7}
                    ],
                },
            ],
        }
    ]

    result = attach_visual_evidence(
        structure,
        [_visual("v-subtrees")],
        page_count=7,
        include_extended_diagnostics=True,
    )

    assert [ref["visual_id"] for ref in structure[0]["visual_refs"]] == ["v-subtrees"]
    assert result.diagnostics["common_ancestor_visual_ref_count"] == 1


def test_multiple_roots_without_common_node_remain_unattached() -> None:
    structure = [
        {"node_id": "root-a", "start_index": 7, "end_index": 7},
        {"node_id": "root-b", "start_index": 7, "end_index": 7},
    ]

    result = attach_visual_evidence(
        structure,
        [_visual("v-global")],
        page_count=7,
        include_extended_diagnostics=True,
    )

    assert all("visual_refs" not in node for node in structure)
    assert result.diagnostics["common_ancestor_visual_ref_count"] == 0
    assert result.diagnostics["ambiguous_page_visual_ref_count"] == 1
    assert result.diagnostics["unattached_visual_ref_count"] == 1


def test_missing_covering_node_remains_unattached() -> None:
    structure = [{"node_id": "root", "start_index": 1, "end_index": 3}]

    result = attach_visual_evidence(
        structure,
        [_visual("v-outside", page=4)],
        page_count=4,
        include_extended_diagnostics=True,
    )

    assert "visual_refs" not in structure[0]
    assert result.diagnostics["ambiguous_page_visual_ref_count"] == 0
    assert result.diagnostics["unattached_visual_ref_count"] == 1


def test_duplicate_visual_id_is_attached_only_once() -> None:
    structure = [{"node_id": "root", "start_index": 1, "end_index": 3}]

    result = attach_visual_evidence(
        structure,
        [_visual("v-duplicate", page=2), _visual("v-duplicate", page=2)],
        page_count=3,
        include_extended_diagnostics=True,
    )

    assert [ref["visual_id"] for ref in structure[0]["visual_refs"]] == ["v-duplicate"]
    assert result.diagnostics["page_fallback_visual_ref_count"] == 1


def test_invalid_range_is_excluded_from_candidates_and_diagnosed() -> None:
    structure = [{"node_id": "invalid", "start_index": 3, "end_index": 2}]

    result = attach_visual_evidence(
        structure,
        [_visual("v-invalid", page=2)],
        page_count=3,
        include_extended_diagnostics=True,
    )

    assert "visual_refs" not in structure[0]
    assert result.diagnostics["invalid_range_count"] == 1
    assert result.diagnostics["unattached_visual_ref_count"] == 1


def test_direct_owner_wins_when_parent_range_is_incomplete() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 1,
            "nodes": [
                {"node_id": "child", "start_index": 7, "end_index": 7}
            ],
        }
    ]

    result = attach_visual_evidence(
        structure,
        [_visual("v-direct")],
        page_count=7,
        owner_node_ids={"v-direct": "child"},
        include_extended_diagnostics=True,
    )

    assert [item["visual_id"] for item in structure[0]["nodes"][0]["visual_refs"]] == [
        "v-direct"
    ]
    assert result.diagnostics["direct_visual_ref_count"] == 1
    assert result.diagnostics["page_fallback_visual_ref_count"] == 0
    assert structure[0]["nodes"][0]["visual_refs"][0]["attachment_mode"] == "direct_block"
    clear_attachment_modes(structure)
    assert "attachment_mode" not in structure[0]["nodes"][0]["visual_refs"][0]


def test_mineru_parent_range_covers_nested_visual_block_page() -> None:
    blocks = [
        MinerUBlock("doc-title", 1, 0, "title", "Document", (0, 0, 100, 20), 1),
        MinerUBlock("title-1", 1, 1, "title", "1. Parent", (0, 0, 100, 20), 1),
        MinerUBlock("body-1", 1, 2, "text", "Parent body", (0, 30, 100, 50), None),
        MinerUBlock("title-2", 2, 3, "title", "1.1 Child", (0, 0, 100, 20), 2),
        MinerUBlock(
            "image-1",
            3,
            4,
            "image",
            "",
            (10, 100, 90, 180),
            None,
            visual_id="v-child",
            asset_id="asset-" + "a" * 64,
        ),
    ]

    result = build_mineru_tree(blocks, page_count=3, fallback_title="Document")

    parent = result.structure[0]
    child = parent["nodes"][0]
    assert parent["start_index"] == 1
    assert parent["end_index"] == 3
    assert child["start_index"] == 2
    assert child["end_index"] == 3
    assert result.diagnostics["range_containment_correction_count"] == 1
    assert result.visual_owner_node_ids == {"v-child": child["node_id"]}

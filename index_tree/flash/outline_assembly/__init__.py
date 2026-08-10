"""Outline assembly chain. This module turns heading candidates and labeled section regions into the final
nested outline tree. It groups candidates by numbering depth, style signature,
script compatibility, document order, and local clusters, then serializes the
tree into the public PageIndex JSON shape.
"""

# --------------------------------------------------------------------------- #
# Numbering-pattern clique selection.
# --------------------------------------------------------------------------- #


from .candidates import (
    HeadingCandidate,
    OutlineNode,
    compare_heading_order,
    heading_order_key,
    is_script_compatible,
    heading_signature,
    parent_signature,
    cached_signature,
    is_in_oo_range,
    has_style_neighbor,
)
from .style_context import (
    StyleCluster,
    pick_style_bucket,
    has_conflict_in_context,
    is_compatible_with_context,
    OutlineContext,
    NumberingTrie,
    insert_numbering,
    count_sibling_numberings,
    OutlineState,
    compare_heading_depth,
)
from .cliques import (
    find_keyword_clique,
    CliqueFilterContext,
    detect_body_headings,
    partition_candidates,
    interleave_clusters,
)
from .selection import (
    min_font_distance,
    should_reject_heading,
    push_heading_to_state,
    HierarchyStack,
    find_parent_heading,
    extract_sub_headings,
    extract_top_level_headings,
    is_outline_valid,
    is_chapter_outline_valid,
)
from .assembly import (
    mark_outline_block_types,
    compute_max_heading_gap,
    has_table_or_prominent,
    is_landscape_or_empty as is_landscape_or_empty,
    build_heading_from_block,
    assemble_outline,
    outline_to_dict_tree,
)

__all__ = [
    "HeadingCandidate", "OutlineNode",
    "compare_heading_order", "heading_order_key", "compare_heading_depth",
    "is_script_compatible", "heading_signature", "parent_signature", "cached_signature", "is_in_oo_range", "has_style_neighbor", "pick_style_bucket", "has_conflict_in_context", "is_compatible_with_context",
    "StyleCluster", "OutlineContext", "NumberingTrie", "insert_numbering", "count_sibling_numberings",
    "OutlineState",
    "find_keyword_clique", "detect_body_headings", "CliqueFilterContext",
    "partition_candidates", "interleave_clusters", "push_heading_to_state", "should_reject_heading", "find_parent_heading", "HierarchyStack", "extract_sub_headings", "min_font_distance",
    "extract_top_level_headings", "is_outline_valid", "is_chapter_outline_valid", "mark_outline_block_types", "compute_max_heading_gap", "has_table_or_prominent",
    "build_heading_from_block",
    "assemble_outline",
    "outline_to_dict_tree",
]

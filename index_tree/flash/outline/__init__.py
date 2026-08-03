"""Heading predicates and section-keyword helpers. The full outline tree is assembled in ``outline_assembly``. This module keeps
the lower-level heading checks that decide whether a block is a plausible
outline heading based on numbering, style, geometry, and section-keyword tries.
"""

from .filtering import (
    SECTION_KEYWORD_TRIE,
    heading_order_key,
    is_heading_candidate,
    collect_headings,
    filter_by_clique,
)
from .tree import (
    extract_top_level_headings,
    assign_levels,
    build_tree,
    validate,
)

__all__ = [
    "is_heading_candidate",
    "collect_headings",
    "filter_by_clique",
    "assign_levels",
    "build_tree",
    "validate",
    "extract_top_level_headings",
    "SECTION_KEYWORD_TRIE",
    "heading_order_key",
]

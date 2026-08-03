"""
Block classification for header/footer, watermark, boilerplate, TOC-page, and
reference-list marking. The module combines recurrence hashes, page-number
patterns, body-paragraph gates, cross-page geometry, and numeric-column
clustering. The dot-leader and page-number gates intentionally use Unicode
number properties so fullwidth and non-Latin digits are handled consistently.
"""

from .keyword_tables import (
    COPYRIGHT_TRIE,
    VOLUME_WORDS_TRIE,
    TOC_TITLES_TRIE,
    FIGURE_KEYWORDS_TRIE,
    TABLE_KEYWORDS_TRIE,
    CHART_KEYWORDS_TRIE,
    APPENDIX_SECTION_TRIE,
    INTRODUCTION_SECTION_TRIE,
    BOX_KEYWORD_TRIE,
    KEYWORDS_SECTION_TRIE,
)
from .body_text import (
    record_recurring_text,
    is_body_paragraph,
    span_style_text_key,
    normalized_block_text,
    span_page_number,
    longest_word_and_number,
)
from .header_footer import (
    PageMarkState,
    record_marked_block,
    is_header_positioned,
    has_adjacent_page_numbers,
    mark_header_footer,
    walk_from_page_edge,
    find_cross_page_match,
    HeaderFooterContext,
    bounded_edit_distance,
    detect_header_footer,
)
from .toc_boilerplate import (
    mark_watermarks,
    is_boilerplate_block,
    NumberColumnCluster,
    extract_number_column,
    pick_nearer_cluster,
    detect_toc_range,
    mark_toc_and_boilerplate,
)

__all__ = [
    "is_body_paragraph", "record_recurring_text", "span_style_text_key", "normalized_block_text", "span_page_number", "longest_word_and_number", "record_marked_block", "PageMarkState", "is_header_positioned", "has_adjacent_page_numbers", "mark_header_footer", "walk_from_page_edge", "find_cross_page_match",
    "HeaderFooterContext", "detect_header_footer", "mark_watermarks",
    "is_boilerplate_block", "NumberColumnCluster", "extract_number_column", "pick_nearer_cluster", "detect_toc_range", "mark_toc_and_boilerplate",
    "bounded_edit_distance",
    "COPYRIGHT_TRIE", "VOLUME_WORDS_TRIE", "TOC_TITLES_TRIE", "FIGURE_KEYWORDS_TRIE", "TABLE_KEYWORDS_TRIE", "CHART_KEYWORDS_TRIE", "APPENDIX_SECTION_TRIE", "INTRODUCTION_SECTION_TRIE", "BOX_KEYWORD_TRIE", "KEYWORDS_SECTION_TRIE",
]

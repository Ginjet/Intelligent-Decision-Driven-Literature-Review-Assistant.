"""Per-page heading-candidate detection. This module builds and filters heading candidates from page blocks. It combines
numbering recognition, chapter/appendix keywords, local neighbor geometry,
font/style signals, cross-page rejection, and page-level candidate filtering
before handing candidates to outline assembly.
"""

from .keyword_tables import (
    SECTION_KEYWORDS_TRIE,
    ABSTRACT_KEYWORDS_TRIE,
    REFERENCES_TRIE,
    APPENDIX_SECTION_TRIE,
    INTRODUCTION_SECTION_TRIE,
    BOX_KEYWORD_TRIE,
    KEYWORDS_SECTION_TRIE,
    CHAPTER_WORDS_TRIE,
    APPENDIX_KEYWORDS_TRIE,
    ABSTRACT_KEYWORDS_SET,
    REFERENCES_SET,
    NUMBERED_PREFIX_RE,
    DEAD_DIGIT_RE,
    ENGLISH_WORD_TO_NUMBER,
    ROMAN_NUMERAL_MAP,
    FORMULA_CHAR_WEIGHTS,
)
from .text_checks import (
    similar_style,
    is_heading_continuation,
    matches_abstract,
    matches_references,
    vertically_close,
    is_equation_adjacent_line,
    has_substantive_content,
    is_cover_page,
    token_to_number,
    letter_to_ordinal,
)
from .neighbors import (
    BlockNeighborCache,
    compute_bucket_span,
    neighbor_above,
    body_neighbor_above,
    neighbor_right,
    closest_body_neighbor_above,
    PageNeighborMap,
)
from .candidates import (
    PageScanState,
    push_candidate,
    make_heading_candidate,
    make_plain_candidate,
    make_body_heading_candidate,
    make_numbered_candidate,
)
from .detectors import (
    detect_numbered_heading,
    detect_labeled_heading,
    detect_chapter_appendix,
    detect_box_heading,
    classify_heading,
    is_acceptable_heading,
    try_classify_heading,
    is_too_wide_for_heading,
    passes_neighbor_check,
    has_competing_labeled_heading,
)
from .style_detectors import (
    detect_font_heading,
    detect_heading_with_body,
)
from .page_scan import (
    scan_page_headings,
    DocCandidateCollector,
    filter_page_candidates,
    build_doc_heading_candidates,
)

__all__ = [
    "SECTION_KEYWORDS_TRIE", "ABSTRACT_KEYWORDS_TRIE", "ABSTRACT_KEYWORDS_SET", "REFERENCES_TRIE", "REFERENCES_SET", "APPENDIX_SECTION_TRIE", "INTRODUCTION_SECTION_TRIE", "BOX_KEYWORD_TRIE", "KEYWORDS_SECTION_TRIE", "CHAPTER_WORDS_TRIE", "APPENDIX_KEYWORDS_TRIE",
    "ROMAN_NUMERAL_MAP", "ENGLISH_WORD_TO_NUMBER", "FORMULA_CHAR_WEIGHTS", "NUMBERED_PREFIX_RE", "DEAD_DIGIT_RE",
    "is_heading_continuation", "similar_style", "matches_abstract", "matches_references", "vertically_close", "is_equation_adjacent_line", "has_substantive_content", "is_cover_page", "token_to_number", "letter_to_ordinal",
    "BlockNeighborCache", "compute_bucket_span", "neighbor_above", "body_neighbor_above", "neighbor_right", "closest_body_neighbor_above",
    "PageNeighborMap", "PageScanState", "DocCandidateCollector", "filter_page_candidates",
    "classify_heading", "is_acceptable_heading", "try_classify_heading", "push_candidate", "detect_numbered_heading", "make_heading_candidate", "detect_labeled_heading", "make_body_heading_candidate", "detect_heading_with_body", "detect_chapter_appendix",
    "is_too_wide_for_heading", "passes_neighbor_check", "make_plain_candidate", "make_numbered_candidate", "has_competing_labeled_heading", "detect_font_heading", "scan_page_headings", "detect_box_heading",
    "build_doc_heading_candidates",
]

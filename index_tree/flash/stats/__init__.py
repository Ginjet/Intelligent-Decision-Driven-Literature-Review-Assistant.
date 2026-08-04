"""Page-level and document-level layout statistics. The statistics layer computes weighted percentiles, dominant styles, script
families, page spacing measures, and document-wide recurrence signals used by
classification and outline assembly.
"""

from .scripts import (
    SCRIPT_BUCKET_TABLE,
    char_script_bucket,
    SCRIPT_FAMILY_WEIGHTS,
    ScriptHistogram,
    tally_scripts,
    dominant_script_family,
)
from .aggregates import (
    weighted_percentile,
    style_key,
    PageStats,
    compute_page_stats,
    DocStats,
    compute_doc_stats,
    column_index_of,
)
from ..model import info_weight

__all__ = [
    "weighted_percentile",
    "style_key",
    "PageStats",
    "compute_page_stats",
    "DocStats",
    "compute_doc_stats",
    "column_index_of",
    "info_weight",
    "char_script_bucket",
    "tally_scripts",
    "dominant_script_family",
    "ScriptHistogram",
    "SCRIPT_FAMILY_WEIGHTS",
    "SCRIPT_BUCKET_TABLE",
]

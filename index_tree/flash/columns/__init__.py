"""
Column detection via sweep-line gutter scoring and recursive page splitting.

The detector builds horizontal and vertical sweep events, scores candidate
gutters, assigns column indexes to lines, and returns column rectangles used by
the second line-clustering pass. Direction code 0 scans vertical positions to
find row breaks; direction code 1 scans horizontal positions to find column
breaks.
"""

from .gutters import (
    SweepEvent,
    SplitCandidate,
    ColumnDetectionContext,
    collect_gutter_candidates,
)
from .splitting import (
    assign_column_index,
    recursive_split,
    detect_columns,
    columns_to_x_bounds,
)

__all__ = [
    "SweepEvent",
    "SplitCandidate",
    "ColumnDetectionContext",
    "collect_gutter_candidates",
    "assign_column_index",
    "recursive_split",
    "detect_columns",
    "columns_to_x_bounds",
]

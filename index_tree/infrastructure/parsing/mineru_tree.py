"""Build a deterministic PDF navigation tree from normalized MinerU blocks.

MinerU owns block identity, title detection, reading order, and direct content
boundaries. :mod:`flash_hierarchy` is allowed to change only title parents.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import median
from typing import Any

from .flash_hierarchy import (
    HeadingView,
    ParentDecision,
    assemble_hierarchy,
    parse_heading_numbering,
    resolve_numbering_context,
)


_TITLE_TYPE = "title"
_BOILERPLATE_TYPES = frozenset(
    {"header", "footer", "page_header", "page_footer", "page_number"}
)
_FRONT_MATTER_LABELS = (
    ("executive summary", "Executive Summary"),
    ("abstract", "Abstract"),
    ("summary", "Summary"),
    ("preface", "Preface"),
    ("foreword", "Foreword"),
    ("overview", "Overview"),
    ("\u6267\u884c\u6458\u8981", "\u6267\u884c\u6458\u8981"),
    ("\u6458\u8981", "\u6458\u8981"),
    ("\u524d\u8a00", "\u524d\u8a00"),
    ("\u5e8f\u8a00", "\u5e8f\u8a00"),
    ("\u6982\u8ff0", "\u6982\u8ff0"),
)
_FRONT_MATTER_SEPARATORS = frozenset(":\uff1a\u2014\u2013-\n\r")
_HIERARCHY_DATA_ERRORS = (ValueError, TypeError, KeyError, IndexError)


@dataclass(frozen=True, slots=True)
class MinerUBlock:
    block_id: str
    page: int
    order: int
    content_type: str
    text: str
    bbox: tuple[float, float, float, float] | None
    mineru_level: int | None
    confidence: float | None = None
    visual_id: str | None = None
    asset_id: str | None = None
    source: str = "source_content_list_v2.json"


@dataclass(frozen=True, slots=True)
class MinerUTreeResult:
    structure: list[dict]
    doc_title: str
    document_block_ids: tuple[str, ...]
    direct_block_ids: dict[str, tuple[str, ...]]
    visual_owner_node_ids: dict[str, str]
    diagnostics: dict


@dataclass(frozen=True, slots=True)
class _NavigationAnchor:
    source_id: str
    title: str
    source_block: MinerUBlock
    derived_front_matter: bool


@dataclass(frozen=True, slots=True)
class _Partition:
    doc_title_block: MinerUBlock | None
    anchors: tuple[_NavigationAnchor, ...]
    document_block_ids: tuple[str, ...]
    direct_block_ids: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _SerializedTree:
    structure: list[dict]
    node_id_by_source: Mapping[str, str]
    direct_block_ids: dict[str, tuple[str, ...]]
    depth_by_source: Mapping[str, int]
    range_containment_correction_count: int


def build_mineru_tree(
    blocks: Sequence[MinerUBlock],
    page_count: int,
    fallback_title: str,
) -> MinerUTreeResult:
    """Build a tree without moving, copying, or dropping normalized content."""

    ordered = _validate_and_order_blocks(blocks, page_count=page_count)
    clean_fallback_title = _clean_fallback_title(fallback_title)
    partition = _partition_blocks(ordered)
    doc_title = (
        partition.doc_title_block.text
        if partition.doc_title_block is not None
        else clean_fallback_title
    )

    if not partition.anchors:
        return _single_node_fallback(
            ordered,
            partition=partition,
            doc_title=doc_title,
            fallback_title=clean_fallback_title,
        )

    block_by_id = {item.block_id: item for item in ordered}
    views = _adapt_headings(partition.anchors, ordered)
    fallback_reason: str | None = None

    try:
        numbered = [
            replace(view, numbering=parse_heading_numbering(view.title))
            for view in views
        ]
        resolved = list(resolve_numbering_context(numbered))
        parents, decisions = assemble_hierarchy(resolved)
        _enforce_front_matter_roots(resolved, parents, decisions)
        serialized = _serialize_tree(
            resolved,
            parents,
            anchors=partition.anchors,
            direct_source_ids=partition.direct_block_ids,
            block_by_id=block_by_id,
            page_count=page_count,
        )
        hierarchy_mode = "full"
    except _HIERARCHY_DATA_ERRORS as exc:
        fallback_reason = f"{type(exc).__name__}: {exc}"
        resolved = views
        parents, decisions = _assemble_shallow_hierarchy(resolved)
        _enforce_front_matter_roots(resolved, parents, decisions)
        serialized = _serialize_tree(
            resolved,
            parents,
            anchors=partition.anchors,
            direct_source_ids=partition.direct_block_ids,
            block_by_id=block_by_id,
            page_count=page_count,
        )
        hierarchy_mode = "shallow_fallback"

    visual_owners = _visual_owner_node_ids(
        ordered,
        serialized.direct_block_ids,
    )
    diagnostics = _build_diagnostics(
        ordered,
        partition=partition,
        headings=resolved,
        parents=parents,
        decisions=decisions,
        serialized=serialized,
        visual_owners=visual_owners,
        hierarchy_mode=hierarchy_mode,
        fallback_reason=fallback_reason,
    )
    return MinerUTreeResult(
        structure=serialized.structure,
        doc_title=doc_title,
        document_block_ids=partition.document_block_ids,
        direct_block_ids=serialized.direct_block_ids,
        visual_owner_node_ids=visual_owners,
        diagnostics=diagnostics,
    )


def _validate_and_order_blocks(
    blocks: Sequence[MinerUBlock],
    *,
    page_count: int,
) -> tuple[MinerUBlock, ...]:
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 1:
        raise ValueError("page_count must be a positive integer")
    if isinstance(blocks, (str, bytes, bytearray)) or not isinstance(blocks, Sequence):
        raise TypeError("blocks must be a sequence of MinerUBlock values")

    checked: list[MinerUBlock] = []
    block_ids: set[str] = set()
    orders: set[int] = set()
    for item in blocks:
        if not isinstance(item, MinerUBlock):
            raise TypeError("blocks must contain only MinerUBlock values")
        if not isinstance(item.block_id, str) or not item.block_id.strip():
            raise ValueError("MinerU block_id must be a non-empty string")
        if item.block_id in block_ids:
            raise ValueError(f"duplicate MinerU block_id: {item.block_id}")
        if isinstance(item.page, bool) or not isinstance(item.page, int):
            raise ValueError(f"invalid page for MinerU block {item.block_id}")
        if item.page < 1 or item.page > page_count:
            raise ValueError(f"MinerU block page is outside document: {item.block_id}")
        if isinstance(item.order, bool) or not isinstance(item.order, int):
            raise ValueError(f"invalid order for MinerU block {item.block_id}")
        if item.order in orders:
            raise ValueError(f"duplicate MinerU block order: {item.order}")
        if not isinstance(item.content_type, str) or not item.content_type.strip():
            raise ValueError(f"invalid content_type for MinerU block {item.block_id}")
        if not isinstance(item.text, str):
            raise ValueError(f"invalid text for MinerU block {item.block_id}")
        if item.mineru_level is not None and (
            isinstance(item.mineru_level, bool)
            or not isinstance(item.mineru_level, int)
            or item.mineru_level < 1
        ):
            raise ValueError(f"invalid MinerU level for block {item.block_id}")
        if item.confidence is not None and (
            isinstance(item.confidence, bool)
            or not isinstance(item.confidence, (int, float))
            or not math.isfinite(float(item.confidence))
            or not 0.0 <= float(item.confidence) <= 1.0
        ):
            raise ValueError(f"invalid confidence for MinerU block {item.block_id}")
        _validate_bbox(item)
        for field_name, value in (
            ("visual_id", item.visual_id),
            ("asset_id", item.asset_id),
            ("source", item.source),
        ):
            if not isinstance(value, str) or not value.strip():
                if value is None and field_name != "source":
                    continue
                raise ValueError(
                    f"invalid {field_name} for MinerU block {item.block_id}"
                )
        block_ids.add(item.block_id)
        orders.add(item.order)
        checked.append(item)

    return tuple(sorted(checked, key=lambda item: item.order))


def _validate_bbox(block: MinerUBlock) -> None:
    if block.bbox is None:
        return
    if not isinstance(block.bbox, (list, tuple)) or len(block.bbox) != 4:
        raise ValueError(f"invalid bbox for MinerU block {block.block_id}")
    values: list[float] = []
    for value in block.bbox:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid bbox for MinerU block {block.block_id}")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"invalid bbox for MinerU block {block.block_id}")
        values.append(number)
    left, top, right, bottom = values
    if right < left or bottom < top:
        raise ValueError(f"invalid bbox for MinerU block {block.block_id}")


def _clean_fallback_title(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("fallback_title must be a string")
    return value.strip() or "Document content"


def _content_type(block: MinerUBlock) -> str:
    return block.content_type.strip().casefold()


def _is_title(block: MinerUBlock) -> bool:
    return _content_type(block) == _TITLE_TYPE


def _select_document_title(
    blocks: Sequence[MinerUBlock],
) -> MinerUBlock | None:
    first_title = next((item for item in blocks if _is_title(item)), None)
    if (
        first_title is not None
        and first_title.page == 1
        and first_title.mineru_level == 1
    ):
        return first_title
    return None


def _front_matter_label(text: str) -> str | None:
    candidate = text.strip()
    folded = candidate.casefold()
    for expected, canonical in _FRONT_MATTER_LABELS:
        if folded == expected:
            return canonical
        if not folded.startswith(expected):
            continue
        remainder = candidate[len(expected) :].lstrip()
        if remainder and remainder[0] in _FRONT_MATTER_SEPARATORS:
            return canonical
    return None


def _partition_blocks(blocks: Sequence[MinerUBlock]) -> _Partition:
    doc_title_block = _select_document_title(blocks)
    doc_title_id = doc_title_block.block_id if doc_title_block is not None else None
    navigable_titles = [
        item for item in blocks if _is_title(item) and item.block_id != doc_title_id
    ]
    first_title_order = navigable_titles[0].order if navigable_titles else None

    derived_labels: dict[str, str] = {}
    if first_title_order is not None:
        for item in blocks:
            if item.order >= first_title_order:
                break
            if _is_title(item) or _content_type(item) in _BOILERPLATE_TYPES:
                continue
            label = _front_matter_label(item.text)
            if label is not None:
                derived_labels[item.block_id] = label

    anchors: list[_NavigationAnchor] = []
    anchor_by_block_id: dict[str, _NavigationAnchor] = {}
    for item in blocks:
        if item.block_id in derived_labels:
            anchor = _NavigationAnchor(
                source_id=f"front:{item.block_id}",
                title=derived_labels[item.block_id],
                source_block=item,
                derived_front_matter=True,
            )
        elif _is_title(item) and item.block_id != doc_title_id:
            anchor = _NavigationAnchor(
                source_id=f"title:{item.block_id}",
                title=item.text,
                source_block=item,
                derived_front_matter=False,
            )
        else:
            continue
        anchors.append(anchor)
        anchor_by_block_id[item.block_id] = anchor

    document_block_ids: list[str] = []
    direct: dict[str, list[str]] = {item.source_id: [] for item in anchors}
    current: _NavigationAnchor | None = None
    for item in blocks:
        if item.block_id == doc_title_id:
            document_block_ids.append(item.block_id)
            continue
        anchor = anchor_by_block_id.get(item.block_id)
        if anchor is not None:
            current = anchor
            if anchor.derived_front_matter:
                direct[anchor.source_id].append(item.block_id)
            continue
        if _is_title(item):
            raise ValueError(f"unpartitioned MinerU title block: {item.block_id}")
        if current is None:
            document_block_ids.append(item.block_id)
        else:
            direct[current.source_id].append(item.block_id)

    _validate_content_partition(
        blocks,
        document_block_ids=document_block_ids,
        direct_block_ids=direct,
    )
    return _Partition(
        doc_title_block=doc_title_block,
        anchors=tuple(anchors),
        document_block_ids=tuple(document_block_ids),
        direct_block_ids={key: tuple(value) for key, value in direct.items()},
    )


def _validate_content_partition(
    blocks: Sequence[MinerUBlock],
    *,
    document_block_ids: Sequence[str],
    direct_block_ids: Mapping[str, Sequence[str]],
) -> None:
    expected = {item.block_id for item in blocks if not _is_title(item)}
    assigned = Counter(document_block_ids)
    for block_ids in direct_block_ids.values():
        assigned.update(block_ids)
    for block_id in expected:
        if assigned[block_id] != 1:
            raise ValueError(
                f"MinerU content block must have one owner: {block_id}"
            )
    unexpected = {block_id for block_id in assigned if block_id not in expected}
    unexpected.difference_update(
        item.block_id for item in blocks if _is_title(item)
    )
    if unexpected:
        raise ValueError(f"unknown content block ownership: {sorted(unexpected)!r}")


def _adapt_headings(
    anchors: Sequence[_NavigationAnchor],
    blocks: Sequence[MinerUBlock],
) -> list[HeadingView]:
    heading_heights = [
        _bbox_metrics(item.source_block)[0]
        for item in anchors
        if item.source_block.bbox is not None
    ]
    typical_height = median(heading_heights) if heading_heights else 0.0
    single_line_heights = [
        height for height in heading_heights if not typical_height or height <= typical_height
    ]
    typical_line_height = (
        median(single_line_heights) if single_line_heights else typical_height
    )
    page_widths: dict[int, float] = {}
    for item in blocks:
        if item.bbox is None:
            continue
        page_widths[item.page] = max(page_widths.get(item.page, 0.0), item.bbox[2])

    views: list[HeadingView] = []
    for anchor in anchors:
        item = anchor.source_block
        numbering = parse_heading_numbering(anchor.title)
        height, width, left, center = _bbox_metrics(item)
        page_width = page_widths.get(item.page, 0.0)
        centered = bool(
            page_width
            and width < page_width * 0.9
            and abs(center - page_width / 2.0) <= max(12.0, page_width * 0.08)
        )
        estimated_lines = (
            max(1, round(height / typical_line_height))
            if typical_line_height and height
            else 1
        )
        effective_height = height / estimated_lines if height else typical_line_height
        size_proxy = (
            effective_height / typical_line_height
            if typical_line_height and effective_height
            else 1.0
        )
        caps_heavy = _caps_heavy(anchor.title)
        prominent = bool(
            item.mineru_level == 1
            or (
                typical_line_height
                and effective_height > typical_line_height * 1.25
            )
        )
        confidence_score = (
            (float(item.confidence) - 0.5) * 0.1
            if item.confidence is not None
            else 0.0
        )
        score = size_proxy + confidence_score
        if caps_heavy:
            score += 0.1
        if centered:
            score += 0.1
        if prominent:
            score += 0.2
        width_ratio = width / page_width if page_width else 0.0
        left_ratio = left / page_width if page_width else 0.0
        style_signature = (
            round(size_proxy, 1),
            round(width_ratio, 1),
            round(left_ratio, 1),
            estimated_lines > 1,
            _length_bucket(anchor.title),
            caps_heavy,
            centered,
            _has_terminal_punctuation(anchor.title),
            _confidence_bucket(item.confidence),
            item.mineru_level,
        )
        diagnostic_labels: list[str] = []
        if item.confidence is not None and item.confidence < 0.5:
            diagnostic_labels.append("low_confidence")
        if numbering.ambiguous:
            diagnostic_labels.append("ambiguous_numbering")
        views.append(
            HeadingView(
                source_id=anchor.source_id,
                title=anchor.title,
                page=item.page,
                order=item.order,
                numbering=numbering,
                section_kind=_section_kind(numbering, anchor),
                style_signature=style_signature,
                score=score,
                size_proxy=size_proxy,
                caps_heavy=caps_heavy,
                centered=centered,
                skewed=False,
                bold=False,
                prominent=prominent,
                level_hint=item.mineru_level,
                diagnostic_labels=tuple(diagnostic_labels),
            )
        )
    return views


def _bbox_metrics(block: MinerUBlock) -> tuple[float, float, float, float]:
    if block.bbox is None:
        return 0.0, 0.0, 0.0, 0.0
    left, top, right, bottom = (float(value) for value in block.bbox)
    return bottom - top, right - left, left, (left + right) / 2.0


def _caps_heavy(text: str) -> bool:
    letters = [character for character in text if character.isalpha()]
    return bool(letters) and sum(character.isupper() for character in letters) / len(
        letters
    ) >= 0.75


def _length_bucket(text: str) -> str:
    length = len(text.strip())
    if length <= 40:
        return "short"
    if length <= 100:
        return "medium"
    return "long"


def _has_terminal_punctuation(text: str) -> bool:
    return text.rstrip().endswith((".", ":", ";", "?", "!", "\u3002", "\uff1a"))


def _confidence_bucket(confidence: float | None) -> str:
    if confidence is None:
        return "unknown"
    if confidence < 0.5:
        return "low"
    if confidence < 0.85:
        return "medium"
    return "high"


def _section_kind(numbering: object, anchor: _NavigationAnchor) -> str:
    if anchor.derived_front_matter:
        return "front_matter"
    kind = getattr(getattr(numbering, "kind", None), "name", "normal").casefold()
    if kind in {"part", "chapter", "appendix", "cjk", "special"}:
        return kind
    return "normal"


def _assemble_shallow_hierarchy(
    headings: Sequence[HeadingView],
    *,
    max_depth: int = 8,
) -> tuple[dict[str, str | None], dict[str, ParentDecision]]:
    parents: dict[str, str | None] = {}
    decisions: dict[str, ParentDecision] = {}
    by_source: dict[str, HeadingView] = {}
    depth_by_source: dict[str, int] = {}
    major_root: str | None = None
    major_kinds = {"ROMAN", "CHAPTER", "PART", "APPENDIX", "CJK"}

    for index, heading in enumerate(headings):
        spec = heading.numbering
        kind_name = getattr(spec.kind, "name", "").upper()
        parent: str | None = None
        evidence = "shallow_root"

        if spec.explicit_depth > 1 and spec.path:
            prefix = spec.path[:-1]
            for previous in reversed(tuple(by_source.values())):
                if (
                    previous.numbering.kind is spec.kind
                    and previous.numbering.path == prefix
                ):
                    parent = previous.source_id
                    evidence = "shallow_explicit_numbering"
                    break
        elif kind_name in {"ALPHA", "DECIMAL"} and major_root is not None:
            parent = major_root
            evidence = "shallow_numbering_system"

        if parent is not None and depth_by_source[parent] >= max_depth:
            parent = None
            evidence = "shallow_depth_limit"
        parents[heading.source_id] = parent
        depth_by_source[heading.source_id] = (
            depth_by_source[parent] + 1 if parent is not None else 1
        )
        decisions[heading.source_id] = ParentDecision(
            left_is_parent=parent is not None,
            peer=parent is None and index > 0,
            evidence=evidence,
        )
        by_source[heading.source_id] = heading

        if kind_name in major_kinds and spec.explicit_depth <= 1:
            major_root = heading.source_id
        elif kind_name == "SPECIAL":
            major_root = None

    return parents, decisions


def _enforce_front_matter_roots(
    headings: Sequence[HeadingView],
    parents: dict[str, str | None],
    decisions: dict[str, ParentDecision],
) -> None:
    """Keep projected front matter separate from the document outline.

    A projected label such as ``Abstract`` is navigation metadata for leading
    content, not a chapter container. Flash may otherwise infer a parent edge
    from its style or order, so only that edge is corrected here. Direct block
    ownership was already fixed before hierarchy assembly.
    """

    front_matter_ids = {
        heading.source_id
        for heading in headings
        if heading.section_kind == "front_matter"
    }
    for source_id, parent_id in parents.items():
        if source_id not in front_matter_ids and parent_id not in front_matter_ids:
            continue
        parents[source_id] = None
        decisions[source_id] = replace(
            decisions[source_id],
            left_is_parent=False,
            peer=True,
            evidence="front_matter_root",
            correction_reason="front_matter_root",
        )


def _serialize_tree(
    headings: Sequence[HeadingView],
    parents: Mapping[str, str | None],
    *,
    anchors: Sequence[_NavigationAnchor],
    direct_source_ids: Mapping[str, tuple[str, ...]],
    block_by_id: Mapping[str, MinerUBlock],
    page_count: int,
) -> _SerializedTree:
    source_ids = [item.source_id for item in headings]
    if len(source_ids) > 10_000:
        raise ValueError("four-digit node_id capacity exceeded")
    if len(set(source_ids)) != len(source_ids):
        raise ValueError("duplicate heading source_id")
    if set(parents) != set(source_ids):
        raise ValueError("parent map must contain every heading exactly once")
    if set(direct_source_ids) != set(source_ids):
        raise ValueError("direct content map must contain every heading exactly once")

    order_by_source = {source_id: index for index, source_id in enumerate(source_ids)}
    children: dict[str, list[str]] = {source_id: [] for source_id in source_ids}
    roots: list[str] = []
    for source_id in source_ids:
        parent = parents[source_id]
        if parent is None:
            roots.append(source_id)
            continue
        if parent not in order_by_source:
            raise ValueError(f"unknown parent source_id: {parent}")
        if order_by_source[parent] >= order_by_source[source_id]:
            raise ValueError("parent must precede child")
        children[parent].append(source_id)

    depth_by_source: dict[str, int] = {}
    for source_id in source_ids:
        trail = {source_id}
        parent = parents[source_id]
        depth = 1
        while parent is not None:
            if parent in trail:
                raise ValueError("cycle in MinerU hierarchy")
            trail.add(parent)
            depth += 1
            if depth > 8:
                raise ValueError("MinerU hierarchy exceeds maximum depth 8")
            parent = parents[parent]
        depth_by_source[source_id] = depth

    dfs_source_ids: list[str] = []

    def collect(source_id: str) -> None:
        dfs_source_ids.append(source_id)
        for child in children[source_id]:
            collect(child)

    for root in roots:
        collect(root)
    if dfs_source_ids != source_ids:
        raise ValueError("hierarchy would change MinerU DFS title order")

    node_id_by_source = {
        source_id: f"{index:04d}" for index, source_id in enumerate(dfs_source_ids)
    }
    heading_by_source = {item.source_id: item for item in headings}
    anchor_by_source = {item.source_id: item for item in anchors}
    range_containment_correction_count = 0

    def serialize(source_id: str) -> dict:
        nonlocal range_containment_correction_count
        heading = heading_by_source[source_id]
        block_ids = direct_source_ids[source_id]
        direct_blocks = [block_by_id[block_id] for block_id in block_ids]
        direct_end = direct_blocks[-1].page if direct_blocks else heading.page
        node: dict[str, Any] = {
            "title": heading.title,
            "node_id": node_id_by_source[source_id],
            "start_index": anchor_by_source[source_id].source_block.page,
            "end_index": direct_end,
            "text": _direct_text(direct_blocks),
        }
        nested = [serialize(child) for child in children[source_id]]
        child_end = max(
            (child["end_index"] for child in nested),
            default=direct_end,
        )
        if child_end > direct_end:
            node["end_index"] = child_end
            range_containment_correction_count += 1
        if nested:
            node["nodes"] = nested
        return node

    structure = [serialize(source_id) for source_id in roots]
    _validate_serialized_ranges(structure, page_count)
    direct_by_node = {
        node_id_by_source[source_id]: tuple(direct_source_ids[source_id])
        for source_id in dfs_source_ids
    }
    return _SerializedTree(
        structure=structure,
        node_id_by_source=node_id_by_source,
        direct_block_ids=direct_by_node,
        depth_by_source=depth_by_source,
        range_containment_correction_count=range_containment_correction_count,
    )


def _direct_text(blocks: Sequence[MinerUBlock]) -> str:
    parts = [
        item.text.strip()
        for item in blocks
        if _content_type(item) not in _BOILERPLATE_TYPES and item.text.strip()
    ]
    return "\n\n".join(parts)


def _validate_serialized_ranges(nodes: Sequence[Mapping[str, Any]], page_count: int) -> None:
    for node in nodes:
        start = node.get("start_index")
        end = node.get("end_index")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or start < 1
            or end < start
            or end > page_count
        ):
            raise ValueError("MinerU tree contains an invalid page range")
        for child in node.get("nodes", []) or []:
            if (
                child.get("start_index", 0) < start
                or child.get("end_index", 0) > end
            ):
                raise ValueError("MinerU parent range does not cover child")
        _validate_serialized_ranges(node.get("nodes", []) or [], page_count)


def _single_node_fallback(
    blocks: Sequence[MinerUBlock],
    *,
    partition: _Partition,
    doc_title: str,
    fallback_title: str,
) -> MinerUTreeResult:
    direct_blocks = [item for item in blocks if not _is_title(item)]
    direct_ids = tuple(item.block_id for item in direct_blocks)
    title = doc_title or fallback_title
    if direct_blocks:
        start_index = direct_blocks[0].page
        end_index = direct_blocks[-1].page
    elif partition.doc_title_block is not None:
        start_index = partition.doc_title_block.page
        end_index = partition.doc_title_block.page
    else:
        start_index = end_index = 1
    structure = [
        {
            "title": title,
            "node_id": "0000",
            "start_index": start_index,
            "end_index": end_index,
            "text": _direct_text(direct_blocks),
        }
    ]
    direct_block_ids = {"0000": direct_ids}
    visual_owners = _visual_owner_node_ids(blocks, direct_block_ids)
    document_block_ids = (
        (partition.doc_title_block.block_id,)
        if partition.doc_title_block is not None
        else ()
    )
    content_count = len(direct_blocks)
    source_title_count = sum(_is_title(item) for item in blocks)
    node_source = (
        _source_block_diagnostic(partition.doc_title_block)
        if partition.doc_title_block is not None
        else None
    )
    diagnostics = {
        "tree_builder": "mineru_flash_hierarchy",
        "hierarchy_mode": "single_node_fallback",
        "source_title_count": source_title_count,
        "document_title_count": int(partition.doc_title_block is not None),
        "navigable_mineru_title_count": 0,
        "derived_front_matter_count": 0,
        "output_node_count": 1,
        "content_block_count": content_count,
        "ambiguous_heading_count": 0,
        "correction_count": 0,
        "direct_visual_ref_count": len(visual_owners),
        "invalid_range_count": 0,
        "range_containment_correction_count": 0,
        "tree_llm_call_count": 0,
        "mineru_title_retention": 1.0,
        "content_coverage": 1.0,
        "duplicate_content_count": 0,
        "document_block_count": len(document_block_ids),
        "node_diagnostics": {
            "0000": {
                "source_block": node_source,
                "source_id": "document-content",
                "derived_front_matter": False,
                "numbering": None,
                "style_cluster": None,
                "final_depth": 1,
                "parent_source_id": None,
                "parent_node_id": None,
                "parent_evidence": "single_node_fallback",
                "diagnostic_labels": [],
                "correction_reason": None,
                "direct_block_ids": list(direct_ids),
                "direct_visual_blocks": _direct_visual_diagnostics(
                    direct_blocks
                ),
            }
        },
    }
    return MinerUTreeResult(
        structure=structure,
        doc_title=doc_title,
        document_block_ids=document_block_ids,
        direct_block_ids=direct_block_ids,
        visual_owner_node_ids=visual_owners,
        diagnostics=diagnostics,
    )


def _visual_owner_node_ids(
    blocks: Sequence[MinerUBlock],
    direct_block_ids: Mapping[str, Sequence[str]],
) -> dict[str, str]:
    block_by_id = {block.block_id: block for block in blocks}
    owners: dict[str, str] = {}
    for node_id, block_ids in direct_block_ids.items():
        for block_id in block_ids:
            if block_id not in block_by_id:
                raise ValueError(f"unknown direct content block: {block_id}")
            visual_id = block_by_id[block_id].visual_id
            if visual_id is None:
                continue
            if visual_id in owners:
                raise ValueError(f"duplicate visual ownership: {visual_id}")
            owners[visual_id] = node_id
    return owners


def _build_diagnostics(
    blocks: Sequence[MinerUBlock],
    *,
    partition: _Partition,
    headings: Sequence[HeadingView],
    parents: Mapping[str, str | None],
    decisions: Mapping[str, ParentDecision],
    serialized: _SerializedTree,
    visual_owners: Mapping[str, str],
    hierarchy_mode: str,
    fallback_reason: str | None,
) -> dict[str, Any]:
    heading_by_source = {item.source_id: item for item in headings}
    anchor_by_source = {item.source_id: item for item in partition.anchors}
    block_by_id = {item.block_id: item for item in blocks}
    source_by_node = {
        node_id: source_id
        for source_id, node_id in serialized.node_id_by_source.items()
    }
    node_diagnostics: dict[str, dict[str, Any]] = {}
    correction_count = 0
    ambiguous_count = 0

    for node_id in sorted(source_by_node):
        source_id = source_by_node[node_id]
        heading = heading_by_source[source_id]
        anchor = anchor_by_source[source_id]
        decision = decisions.get(source_id)
        correction_reason = (
            getattr(decision, "correction_reason", None)
            if decision is not None
            else None
        )
        if correction_reason:
            correction_count += 1
        labels = list(heading.diagnostic_labels)
        if heading.numbering.ambiguous or any("ambiguous" in item for item in labels):
            ambiguous_count += 1
        parent_source_id = parents[source_id]
        direct_ids = serialized.direct_block_ids[node_id]
        direct_blocks = [block_by_id[block_id] for block_id in direct_ids]
        node_diagnostics[node_id] = {
            "source_block": _source_block_diagnostic(anchor.source_block),
            "source_id": source_id,
            "derived_front_matter": anchor.derived_front_matter,
            "numbering": {
                "kind": heading.numbering.kind.name.casefold(),
                "path": list(heading.numbering.path),
                "raw_prefix": heading.numbering.raw_prefix,
                "explicit_depth": heading.numbering.explicit_depth,
                "ambiguous": heading.numbering.ambiguous,
            },
            "style_cluster": list(heading.style_signature),
            "final_depth": serialized.depth_by_source[source_id],
            "parent_source_id": parent_source_id,
            "parent_node_id": (
                serialized.node_id_by_source[parent_source_id]
                if parent_source_id is not None
                else None
            ),
            "parent_evidence": (
                decision.evidence if decision is not None else "missing_decision"
            ),
            "diagnostic_labels": labels,
            "correction_reason": correction_reason,
            "direct_block_ids": list(direct_ids),
            "direct_visual_blocks": _direct_visual_diagnostics(direct_blocks),
        }

    content_ids = [item.block_id for item in blocks if not _is_title(item)]
    assigned = Counter(partition.document_block_ids)
    for block_ids in serialized.direct_block_ids.values():
        assigned.update(block_ids)
    covered_count = sum(assigned[block_id] >= 1 for block_id in content_ids)
    duplicate_count = sum(max(assigned[block_id] - 1, 0) for block_id in content_ids)
    navigable_title_count = sum(
        not item.derived_front_matter for item in partition.anchors
    )
    diagnostics: dict[str, Any] = {
        "tree_builder": "mineru_flash_hierarchy",
        "hierarchy_mode": hierarchy_mode,
        "source_title_count": sum(_is_title(item) for item in blocks),
        "document_title_count": int(partition.doc_title_block is not None),
        "navigable_mineru_title_count": navigable_title_count,
        "derived_front_matter_count": sum(
            item.derived_front_matter for item in partition.anchors
        ),
        "output_node_count": len(partition.anchors),
        "content_block_count": len(content_ids),
        "ambiguous_heading_count": ambiguous_count,
        "correction_count": correction_count,
        "direct_visual_ref_count": len(visual_owners),
        "invalid_range_count": 0,
        "range_containment_correction_count": serialized.range_containment_correction_count,
        "tree_llm_call_count": 0,
        "mineru_title_retention": (
            1.0
            if navigable_title_count == 0
            else sum(
                not item.derived_front_matter for item in partition.anchors
            )
            / navigable_title_count
        ),
        "content_coverage": (
            covered_count / len(content_ids) if content_ids else 1.0
        ),
        "duplicate_content_count": duplicate_count,
        "document_block_count": len(partition.document_block_ids),
        "node_diagnostics": node_diagnostics,
    }
    if fallback_reason is not None:
        diagnostics["fallback_reason"] = fallback_reason
    return diagnostics


def _source_block_diagnostic(block: MinerUBlock) -> dict[str, Any]:
    return {
        "block_id": block.block_id,
        "page": block.page,
        "order": block.order,
        "content_type": block.content_type,
        "bbox": list(block.bbox) if block.bbox is not None else None,
        "mineru_level": block.mineru_level,
        "confidence": block.confidence,
        "source": block.source,
    }


def _direct_visual_diagnostics(
    blocks: Sequence[MinerUBlock],
) -> list[dict[str, str | None]]:
    return [
        {
            "block_id": item.block_id,
            "visual_id": item.visual_id,
            "asset_id": item.asset_id,
            "attachment_mode": "direct_block",
        }
        for item in blocks
        if item.visual_id is not None or item.asset_id is not None
    ]


__all__ = ["MinerUBlock", "MinerUTreeResult", "build_mineru_tree"]

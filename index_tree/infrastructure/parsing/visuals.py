from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import re


VISUAL_NODE_FIELDS = {
    "visual_summary",
    "visual_refs",
    "visual_ref_count",
    "visual_types",
    "visual_pages",
}

_ASSET_ID_RE = re.compile(r"asset-[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class VisualAttachmentResult:
    structure: object
    diagnostics: dict[str, int]


def _coerce_positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def clean_visual_ref(item, page_count=None):
    if not isinstance(item, dict):
        return None

    page = _coerce_positive_int(item.get("page"))
    if page is None:
        return None
    if page_count is not None and page > page_count:
        return None

    raw_visual_id = item.get("visual_id")
    raw_visual_type = item.get("type")
    if raw_visual_id is None or raw_visual_type is None:
        return None

    visual_id = str(raw_visual_id).strip()
    visual_type = str(raw_visual_type).strip().lower()
    if not visual_id or not visual_type:
        return None

    caption = str(item.get("caption", "")).strip() if item.get("caption") is not None else ""
    bbox = item.get("bbox")
    if not isinstance(bbox, list):
        bbox = None

    cleaned = {
        "visual_id": visual_id,
        "type": visual_type,
        "page": page,
        "caption": caption,
        "bbox": bbox,
    }
    asset_id = item.get("asset_id")
    if isinstance(asset_id, str) and _ASSET_ID_RE.fullmatch(asset_id.strip()):
        cleaned["asset_id"] = asset_id.strip()
    return cleaned


def _node_covers_page(node, page):
    start = _coerce_positive_int(node.get("start_index"))
    end = _coerce_positive_int(node.get("end_index"))
    if start is None or end is None:
        return False
    return start <= page <= end


def find_deepest_covering_node(structure, page):
    if isinstance(structure, list):
        for item in structure:
            match = find_deepest_covering_node(item, page)
            if match is not None:
                return match
        return None

    if not isinstance(structure, dict) or not _node_covers_page(structure, page):
        return None

    for child in structure.get("nodes", []) or []:
        match = find_deepest_covering_node(child, page)
        if match is not None:
            return match

    return structure


def _display_type(visual_type):
    return visual_type[:1].upper() + visual_type[1:]


def _format_page_list(pages):
    if not pages:
        return ""
    if len(pages) == 1:
        return f"page {pages[0]}"
    return f"pages {pages[0]}-{pages[-1]}"


def _pluralize_type(visual_type, count):
    if count == 1:
        return visual_type
    if visual_type == "equation":
        return "equations"
    return f"{visual_type}s"


def _format_type_counts(type_counts):
    parts = [
        f"{count} {_pluralize_type(visual_type, count)}"
        for visual_type, count in sorted(type_counts.items())
        if count
    ]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + f", {parts[-1]}"


def _build_owner_visual_summary(refs):
    parts = []
    for ref in sorted(refs, key=lambda item: (item["page"], item["visual_id"])):
        base = f"Includes {_display_type(ref['type'])} {ref['visual_id']} on page {ref['page']}"
        if ref.get("caption"):
            parts.append(f"{base}: {ref['caption']}")
        else:
            parts.append(f"{base}.")
    return " ".join(parts)


def _build_coverage_visual_summary(total_count, type_counts, pages):
    item_word = "visual item" if total_count == 1 else "visual items"
    page_text = _format_page_list(pages)
    type_text = _format_type_counts(type_counts)
    if page_text and type_text:
        return f"This section contains {total_count} {item_word} across {page_text}: {type_text}."
    if page_text:
        return f"This section contains {total_count} {item_word} across {page_text}."
    return f"This section contains {total_count} {item_word}."


def _clear_visual_fields(structure):
    if isinstance(structure, list):
        for item in structure:
            _clear_visual_fields(item)
        return
    if not isinstance(structure, dict):
        return
    for field in VISUAL_NODE_FIELDS:
        structure.pop(field, None)
    for child in structure.get("nodes", []) or []:
        _clear_visual_fields(child)


def _aggregate_visual_fields(node):
    direct_refs = node.get("visual_refs", [])
    type_counts = Counter(ref["type"] for ref in direct_refs)
    pages = {ref["page"] for ref in direct_refs}
    total_count = len(direct_refs)

    for child in node.get("nodes", []) or []:
        child_count, child_types, child_pages = _aggregate_visual_fields(child)
        total_count += child_count
        type_counts.update(child_types)
        pages.update(child_pages)

    if total_count == 0:
        return 0, Counter(), set()

    sorted_pages = sorted(pages)
    node["visual_ref_count"] = total_count
    node["visual_types"] = {key: type_counts[key] for key in sorted(type_counts) if type_counts[key]}
    node["visual_pages"] = sorted_pages

    if direct_refs:
        node["visual_summary"] = _build_owner_visual_summary(direct_refs)
    else:
        node.pop("visual_refs", None)
        node["visual_summary"] = _build_coverage_visual_summary(
            total_count,
            node["visual_types"],
            sorted_pages,
        )

    return total_count, type_counts, pages


def attach_visual_evidence(
    structure,
    visual_index,
    page_count=None,
    owner_node_ids: Mapping[str, str] | None = None,
):
    """Attach visuals to their deterministic block owner when one is known."""

    diagnostics = {
        "direct_visual_ref_count": 0,
        "page_fallback_visual_ref_count": 0,
        "unattached_visual_ref_count": 0,
    }
    if not visual_index:
        return VisualAttachmentResult(structure, diagnostics)

    _clear_visual_fields(structure)
    node_by_id = {}

    def index_nodes(value):
        if isinstance(value, list):
            for item in value:
                index_nodes(item)
            return
        if not isinstance(value, dict):
            return
        node_id = value.get("node_id")
        if isinstance(node_id, str):
            node_by_id[node_id] = value
        for child in value.get("nodes", []) or []:
            index_nodes(child)

    index_nodes(structure)
    owners = owner_node_ids or {}
    seen_visual_ids = set()

    for item in visual_index:
        ref = clean_visual_ref(item, page_count=page_count)
        if ref is None or ref["visual_id"] in seen_visual_ids:
            continue

        owner = node_by_id.get(owners.get(ref["visual_id"], ""))
        mode = "direct_block"
        if owner is None:
            owner = find_deepest_covering_node(structure, ref["page"])
            mode = "page_fallback"
        seen_visual_ids.add(ref["visual_id"])
        if owner is None:
            diagnostics["unattached_visual_ref_count"] += 1
            continue

        ref["attachment_mode"] = mode
        owner.setdefault("visual_refs", []).append(ref)
        if mode == "direct_block":
            diagnostics["direct_visual_ref_count"] += 1
        else:
            diagnostics["page_fallback_visual_ref_count"] += 1

    if isinstance(structure, list):
        for item in structure:
            if isinstance(item, dict):
                _aggregate_visual_fields(item)
    elif isinstance(structure, dict):
        _aggregate_visual_fields(structure)

    return VisualAttachmentResult(structure, diagnostics)


def enrich_tree_with_visual_evidence(structure, visual_index, page_count=None):
    """Legacy page-range attachment wrapper."""

    result = attach_visual_evidence(
        structure,
        visual_index,
        page_count=page_count,
    ).structure

    def clear_attachment_modes(value):
        if isinstance(value, list):
            for item in value:
                clear_attachment_modes(item)
            return
        if not isinstance(value, dict):
            return
        for ref in value.get("visual_refs", []) or []:
            if isinstance(ref, dict):
                ref.pop("attachment_mode", None)
        for child in value.get("nodes", []) or []:
            clear_attachment_modes(child)

    clear_attachment_modes(result)
    return result

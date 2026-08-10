from __future__ import annotations

from dataclasses import dataclass, field, replace
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

import litellm
import pymupdf
import PyPDF2
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw

from ...config import load_project_environment
from ...pdfium_geometry import (
    PdfiumPageGeometry,
    canonical_bbox_from_pdfium,
    pdfium_bbox_from_canonical,
)
from ..assets import (
    publish_asset_staging,
    stage_asset,
    stable_asset_id,
    unavailable_asset_metadata,
    write_asset_manifest,
)
from .mineru_tree import MinerUBlock


def sanitize_filename(filename, replacement="-"):
    return filename.replace("/", replacement)


def get_pdf_name(pdf_path):
    if isinstance(pdf_path, str):
        return os.path.basename(pdf_path)
    if isinstance(pdf_path, BytesIO):
        pdf_reader = PyPDF2.PdfReader(pdf_path)
        metadata = pdf_reader.metadata
        title = metadata.title if metadata and metadata.title else "Untitled"
        return sanitize_filename(title)
    raise TypeError("pdf_path must be a file path or BytesIO")


def get_page_tokens(pdf_path, model=None, pdf_parser="PyPDF2"):
    if pdf_parser == "PyPDF2":
        pdf_reader = PyPDF2.PdfReader(pdf_path)
        return [
            (
                page.extract_text(),
                litellm.token_counter(model=model, text=page.extract_text()),
            )
            for page in pdf_reader.pages
        ]
    if pdf_parser == "PyMuPDF":
        if isinstance(pdf_path, BytesIO):
            document = pymupdf.open(stream=pdf_path, filetype="pdf")
        elif (
            isinstance(pdf_path, str)
            and os.path.isfile(pdf_path)
            and pdf_path.lower().endswith(".pdf")
        ):
            document = pymupdf.open(pdf_path)
        else:
            raise ValueError("PyMuPDF requires a PDF path or BytesIO")
        return [
            (
                page.get_text(),
                litellm.token_counter(model=model, text=page.get_text()),
            )
            for page in document
        ]
    raise ValueError(f"Unsupported PDF parser: {pdf_parser}")


@dataclass
class PDFParseResult:
    page_list: list[tuple[str, int]]
    pages: list[dict]
    parser_info: dict
    visual_index: list[dict] = field(default_factory=list)
    parsed_blocks: list[dict] = field(default_factory=list)
    parsed_assets: list[dict] = field(default_factory=list)
    mineru_blocks: tuple[MinerUBlock, ...] = ()


@dataclass
class MinerUParseOutput:
    page_texts: list[str]
    visual_index: list[dict]
    parsed_blocks: list[dict] = field(default_factory=list)
    parsed_assets: list[dict] = field(default_factory=list)
    mineru_blocks: tuple[MinerUBlock, ...] = ()
    timings_ms: dict[str, float] = field(default_factory=dict)


class PDFParserError(Exception):
    pass


class MinerUUnavailableError(PDFParserError):
    pass


class MinerUParserError(PDFParserError):
    pass


class PDFPageCountMismatchError(PDFParserError):
    pass


ALLOWED_PDF_PARSERS = {"native", "mineru", "auto"}
ALLOWED_MINERU_BACKENDS = {"hybrid-engine", "pipeline"}
ALLOWED_MINERU_FALLBACK_BACKENDS = {"pipeline", "none"}
ALLOWED_FALLBACK_PARSERS = {"native"}
VISUAL_ITEM_TYPES = {"image", "chart", "table", "equation"}


def _normalize_parser_option(value, default: str) -> str | None:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        return None
    return value.strip().lower()


def validate_pdf_parser(value) -> str:
    parser = _normalize_parser_option(value, "native")
    if parser not in ALLOWED_PDF_PARSERS:
        raise ValueError(f"Unsupported pdf_parser: {value}")
    return parser


def validate_mineru_backend(value) -> str:
    backend = _normalize_parser_option(value, "pipeline")
    if backend not in ALLOWED_MINERU_BACKENDS:
        raise ValueError(f"Unsupported mineru_backend: {value}")
    return backend


def validate_mineru_fallback_backend(value) -> str:
    backend = _normalize_parser_option(value, "pipeline")
    if backend not in ALLOWED_MINERU_FALLBACK_BACKENDS:
        raise ValueError(f"Unsupported mineru_fallback_backend: {value}")
    return backend


def validate_fallback_parser(value) -> str:
    parser = _normalize_parser_option(value, "native")
    if parser not in ALLOWED_FALLBACK_PARSERS:
        raise ValueError("Only fallback_parser='native' is supported")
    return parser


def validate_mineru_hybrid_batch_ratio(value) -> int:
    if value is None or value == "":
        return 8

    if isinstance(value, bool):
        raise ValueError("mineru_hybrid_batch_ratio must be a positive integer")

    if isinstance(value, int):
        ratio = value
    elif isinstance(value, str):
        stripped_value = value.strip()
        if not stripped_value.isdigit():
            raise ValueError("mineru_hybrid_batch_ratio must be a positive integer")
        ratio = int(stripped_value)
    else:
        raise ValueError("mineru_hybrid_batch_ratio must be a positive integer")

    if ratio <= 0:
        raise ValueError("mineru_hybrid_batch_ratio must be a positive integer")

    return ratio


def _log_parser_warning(logger, message: str):
    if logger:
        logger.info({"pdf_parser_warning": message})


def _cuda_is_unavailable() -> bool:
    try:
        import torch
    except Exception:
        return False

    cuda = getattr(torch, "cuda", None)
    is_available = getattr(cuda, "is_available", None)
    if not callable(is_available):
        return False
    try:
        return not bool(is_available())
    except Exception:
        return False


def _ensure_mineru_available(doc):
    if isinstance(doc, BytesIO):
        raise MinerUUnavailableError("MinerU parser requires a PDF file path, not BytesIO")
    if not shutil.which("mineru"):
        raise MinerUUnavailableError("MinerU parser requested but MinerU is not installed")


def _run_mineru_backend(
    pdf_path: str,
    output_dir,
    backend: str,
    batch_ratio: int,
    timings_ms: dict[str, float] | None = None,
):
    env = os.environ.copy()
    project_environment = load_project_environment()
    for key in tuple(env):
        if key.startswith("MINERU_") or key == "HF_TOKEN":
            env.pop(key)
    for key, value in project_environment.items():
        if (
            key.startswith("MINERU_") or key == "HF_TOKEN"
        ) and isinstance(value, str):
            env[key] = value
    # MinerU 3.4.2 treats an explicitly empty value as an invalid torch device.
    if not env.get("MINERU_DEVICE_MODE", "").strip():
        env.pop("MINERU_DEVICE_MODE", None)
    if backend == "hybrid-engine":
        env["MINERU_HYBRID_BATCH_RATIO"] = str(batch_ratio)
    command = ["mineru", "-p", pdf_path, "-o", str(output_dir), "-b", backend]
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if timings_ms is not None:
        timings_ms["mineru_process_ms"] = round(
            (time.perf_counter() - started) * 1000,
            3,
        )
    return completed


def _get_pdf_page_count(pdf_path: str) -> int:
    with open(pdf_path, "rb") as file:
        return len(PyPDF2.PdfReader(file).pages)


def _find_mineru_artifact(output_dir, suffix: str) -> Path | None:
    root = Path(output_dir).resolve()
    for candidate in sorted(root.rglob(f"*{suffix}")):
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return resolved


def _find_content_list(output_dir) -> Path:
    content_path = _find_mineru_artifact(output_dir, "_content_list.json")
    if content_path is not None:
        return content_path
    raise MinerUParserError("MinerU did not produce a content_list JSON file")


def _find_content_list_v2(output_dir) -> Path:
    content_path = _find_mineru_artifact(output_dir, "_content_list_v2.json")
    if content_path is not None:
        return content_path
    raise MinerUParserError("MinerU did not produce a content_list_v2 JSON file")


def _page_list_to_pages(page_list: list[tuple[str, int]]) -> list[dict]:
    return [
        {"page": index, "content": page_text}
        for index, (page_text, _token_count) in enumerate(page_list, start=1)
    ]


def _page_list_to_parsed_blocks(page_list: list[tuple[str, int]]) -> list[dict]:
    """Represent native extraction as one deterministic text block per page."""

    return [
        {
            "page": page,
            "block_id": f"p{page:04d}-b0001",
            "content_type": "text",
            "text": text,
        }
        for page, (text, _token_count) in enumerate(page_list, start=1)
    ]


def _as_text_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return [str(value)]


def _joined_text(value) -> str:
    return "\n\n".join(part.strip() for part in _as_text_list(value) if part and part.strip())


def _normalize_bbox(value) -> tuple[list | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, list) or len(value) != 4:
        return None, "invalid bbox"
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        return None, "invalid bbox"
    return value, None


def _visual_caption(item: dict) -> str:
    return _joined_text(
        [
            *_as_text_list(item.get("table_caption")),
            *_as_text_list(item.get("img_caption")),
            *_as_text_list(item.get("image_caption")),
            *_as_text_list(item.get("chart_caption")),
        ]
    )


def _visual_footnote(item: dict) -> str:
    return _joined_text(
        [
            *_as_text_list(item.get("table_footnote")),
            *_as_text_list(item.get("image_footnote")),
            *_as_text_list(item.get("chart_footnote")),
            *_as_text_list(item.get("footnote")),
        ]
    )


def _visual_text(item: dict) -> str:
    if item.get("type") == "chart" and item.get("content"):
        return str(item["content"]).strip()
    if item.get("text"):
        return str(item["text"]).strip()
    if item.get("equation"):
        return str(item["equation"]).strip()
    return ""


def _visual_latex(item: dict) -> str:
    for key in ("latex", "equation"):
        if item.get(key):
            return str(item[key]).strip()
    return ""


def _needs_vlm(item_type: str, text: str, table_body: str, latex: str) -> bool:
    if item_type == "table":
        return not bool(table_body)
    if item_type == "equation":
        return not bool(latex)
    if item_type == "chart":
        return not bool(text)
    return True


def _build_search_text(*parts: str) -> str:
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


def _extract_visual_item(
    item: dict,
    visual_number: int,
    page_count: int,
    backend: str,
    source_pdf: str,
) -> dict | None:
    item_type = item.get("type")
    if item_type not in VISUAL_ITEM_TYPES:
        return None

    try:
        page_idx = _validate_mineru_page_idx(item.get("page_idx"), page_count)
    except PDFPageCountMismatchError:
        return None

    warnings = []
    bbox, bbox_warning = _normalize_bbox(item.get("bbox"))
    if bbox_warning:
        warnings.append(bbox_warning)

    caption = _visual_caption(item)
    footnote = _visual_footnote(item)
    text = _visual_text(item)
    table_body = str(item.get("table_body", "")).strip() if item.get("table_body") else ""
    latex = _visual_latex(item)
    metadata_text = _build_search_text(caption, footnote, text, table_body, latex)
    search_text = _build_search_text(item_type, metadata_text)

    if bbox is None and not metadata_text:
        return None

    return {
        "visual_id": f"v{visual_number:04d}",
        "type": item_type,
        "page": page_idx + 1,
        "page_idx": page_idx,
        "bbox": bbox,
        "caption": caption,
        "footnote": footnote,
        "text": text,
        "table_body": table_body,
        "latex": latex,
        "source_backend": backend,
        "source_pdf": source_pdf,
        "img_path": None,
        "needs_vlm": _needs_vlm(item_type, text, table_body, latex),
        "search_text": search_text,
        "warnings": warnings,
    }


def _content_list_to_visual_index(
    content_items: list[dict],
    page_count: int,
    backend: str,
    source_pdf: str,
    asset_by_item_index: dict[int, dict] | None = None,
) -> list[dict]:
    visual_index = []
    asset_by_item_index = asset_by_item_index or {}
    for item_index, item in enumerate(content_items):
        visual_item = _extract_visual_item(
            item,
            visual_number=len(visual_index) + 1,
            page_count=page_count,
            backend=backend,
            source_pdf=source_pdf,
        )
        if visual_item:
            asset = asset_by_item_index.get(item_index)
            if asset is not None:
                visual_item["asset_id"] = asset["asset_id"]
                visual_item["img_path"] = asset.get("relative_path")
            visual_index.append(visual_item)
    return visual_index


def _extract_mineru_item_text(item: dict) -> str:
    parts = []
    if item.get("text"):
        parts.append(str(item["text"]))
    if item.get("content") and item.get("type") == "chart":
        parts.append(str(item["content"]))
    parts.extend(_as_text_list(item.get("table_caption")))
    if item.get("table_body"):
        parts.append(str(item["table_body"]))
    parts.extend(_as_text_list(item.get("table_footnote")))
    for key in ("equation", "latex"):
        if item.get(key):
            parts.append(str(item[key]))
    parts.extend(_as_text_list(item.get("img_caption")))
    parts.extend(_as_text_list(item.get("image_caption")))
    parts.extend(_as_text_list(item.get("image_footnote")))
    parts.extend(_as_text_list(item.get("code_caption")))
    if item.get("code_body"):
        parts.append(str(item["code_body"]))
    parts.extend(_as_text_list(item.get("code_footnote")))
    parts.extend(_as_text_list(item.get("list_items")))
    parts.extend(_as_text_list(item.get("chart_caption")))
    parts.extend(_as_text_list(item.get("chart_footnote")))
    parts.extend(_as_text_list(item.get("footnote")))
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


def _validate_mineru_page_idx(page_idx, page_count: int) -> int:
    if (
        isinstance(page_idx, bool)
        or not isinstance(page_idx, int)
        or page_idx < 0
        or page_idx >= page_count
    ):
        raise PDFPageCountMismatchError("MinerU page count mismatch with PDF physical pages")
    return page_idx


def _content_list_to_page_texts(content_items: list[dict], page_count: int) -> list[str]:
    pages = [[] for _ in range(page_count)]
    for item in content_items:
        page_idx = _validate_mineru_page_idx(item.get("page_idx"), page_count)
        text = _extract_mineru_item_text(item)
        if text:
            pages[page_idx].append(text)
    return ["\n\n".join(parts) for parts in pages]


def _normalized_source_ref(raw_path, temp_root: Path) -> str:
    """Return a stable, temporary-root-relative source reference."""

    if not isinstance(raw_path, str) or not raw_path.strip():
        return ""
    candidate = Path(raw_path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(temp_root.resolve()).as_posix()
        except ValueError:
            return candidate.name
    return candidate.as_posix()


def _resolve_mineru_asset(
    raw_path,
    *,
    temp_root: Path,
    content_path: Path,
) -> Path | None:
    """Resolve a MinerU asset only when it stays inside its temp output."""

    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    raw = Path(raw_path)
    candidates = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        candidates.extend((content_path.parent / raw, temp_root / raw))
    root = temp_root.resolve()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        if resolved.is_file():
            return resolved
    return None


def _build_mineru_asset_metadata(
    content_items: list[dict],
    *,
    page_count: int,
    backend: str,
    temp_root: Path,
    content_path: Path,
    asset_staging: str | Path | None,
) -> tuple[list[dict], dict[int, dict]]:
    """Copy visual assets while MinerU's temporary output is still alive."""

    assets = []
    by_item_index = {}
    for item_index, item in enumerate(content_items):
        item_type = item.get("type")
        if item_type not in VISUAL_ITEM_TYPES:
            continue
        page_idx = _validate_mineru_page_idx(item.get("page_idx"), page_count)
        visual_probe = _extract_visual_item(
            item,
            visual_number=1,
            page_count=page_count,
            backend=backend,
            source_pdf="",
        )
        if visual_probe is None:
            continue
        bbox = visual_probe.get("bbox")
        source_ref = _normalized_source_ref(item.get("img_path"), temp_root)
        asset_id = stable_asset_id(
            source_ref,
            page=page_idx + 1,
            item_index=item_index,
            content_type=str(item_type),
            bbox=bbox,
        )
        source_path = _resolve_mineru_asset(
            item.get("img_path"),
            temp_root=temp_root,
            content_path=content_path,
        )
        if asset_staging is not None and source_path is not None:
            try:
                metadata = stage_asset(
                    source_path,
                    asset_staging,
                    asset_id,
                    content_type=str(item_type),
                    page=page_idx + 1,
                    bbox=bbox,
                    metadata={
                        "source_backend": backend,
                        "caption": visual_probe.get("caption", ""),
                    },
                )
            except (OSError, ValueError):
                metadata = unavailable_asset_metadata(
                    asset_id,
                    content_type=str(item_type),
                    page=page_idx + 1,
                    bbox=bbox,
                )
        else:
            reason = "asset_staging_not_configured"
            if source_path is None and item.get("img_path"):
                reason = "asset_source_unavailable"
            metadata = unavailable_asset_metadata(
                asset_id,
                content_type=str(item_type),
                page=page_idx + 1,
                bbox=bbox,
                reason=reason,
            )
        metadata["source_backend"] = backend
        metadata["caption"] = visual_probe.get("caption", "")
        assets.append(metadata)
        by_item_index[item_index] = metadata

    if asset_staging is not None:
        write_asset_manifest(asset_staging, assets)
    return assets, by_item_index


def _content_list_to_parsed_blocks(
    content_items: list[dict],
    page_count: int,
    asset_by_item_index: dict[int, dict] | None = None,
) -> list[dict]:
    """Convert MinerU content-list entries into ordered, source-addressable blocks."""

    blocks = []
    page_orders: dict[int, int] = {}
    asset_by_item_index = asset_by_item_index or {}
    for item_index, item in enumerate(content_items):
        page_idx = _validate_mineru_page_idx(item.get("page_idx"), page_count)
        page = page_idx + 1
        text = _extract_mineru_item_text(item)
        item_type = str(item.get("type") or "text")
        bbox, _warning = _normalize_bbox(item.get("bbox"))
        asset = asset_by_item_index.get(item_index)
        if not text and asset is None:
            continue
        page_order = page_orders.get(page, 0) + 1
        page_orders[page] = page_order
        block = {
            "page": page,
            "block_id": f"p{page:04d}-b{page_order:04d}",
            "content_type": item_type,
            "text": text,
        }
        if asset is not None:
            block["asset_id"] = asset["asset_id"]
        if bbox is not None:
            block["bbox"] = bbox
        blocks.append((page, page_order, block))
    blocks.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in blocks]


_VISUAL_TYPE_ALIASES = {
    "chart": "image",
    "img": "image",
    "image_body": "image",
    "table_body": "table",
    "interline_equation": "equation",
    "equation_interline": "equation",
}


def _visual_match_key(page, content_type, bbox):
    if (
        isinstance(page, bool)
        or not isinstance(page, int)
        or not isinstance(bbox, (list, tuple))
        or len(bbox) != 4
    ):
        return None
    try:
        normalized_bbox = tuple(round(float(value), 3) for value in bbox)
    except (TypeError, ValueError):
        return None
    normalized_type = str(content_type or "").strip().casefold()
    normalized_type = _VISUAL_TYPE_ALIASES.get(normalized_type, normalized_type)
    if normalized_type not in {"image", "table", "equation"}:
        return None
    return page, normalized_type, normalized_bbox


def _flatten_v2_blocks(items: list, backend: str) -> list[dict]:
    if not items:
        return []
    if all(isinstance(item, dict) for item in items):
        return [dict(item) for item in items]
    if all(isinstance(page, list) for page in items):
        flattened = []
        for page_idx, page in enumerate(items):
            if not all(isinstance(item, dict) for item in page):
                raise MinerUParserError(
                    f"{backend} produced content_list_v2 JSON that is not a block list"
                )
            for item in page:
                normalized = dict(item)
                normalized.setdefault("page_idx", page_idx)
                flattened.append(normalized)
        return flattened
    raise MinerUParserError(
        f"{backend} produced content_list_v2 JSON that is not a block list"
    )


def _v2_content_items(value, backend: str) -> list[dict]:
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        items = next(
            (
                value[key]
                for key in ("content_list", "blocks", "layout_dets", "content")
                if isinstance(value.get(key), list)
            ),
            None,
        )
    else:
        items = None
    if not isinstance(items, list):
        raise MinerUParserError(
            f"{backend} produced content_list_v2 JSON that is not a block list"
        )
    return _flatten_v2_blocks(items, backend)


def _v2_page(item: dict, page_count: int) -> int:
    if "page_idx" in item:
        return _validate_mineru_page_idx(item["page_idx"], page_count) + 1
    for key in ("page", "page_no", "page_number"):
        value = item.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= page_count:
            return value
    raise PDFPageCountMismatchError("MinerU V2 page count mismatch with PDF physical pages")


def _v2_text_fragments(value) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        fragments = []
        for item in value:
            fragments.extend(_v2_text_fragments(item))
        return fragments
    if not isinstance(value, dict):
        return []
    fragments = []
    for key, item in value.items():
        if (
            key in {
                "text",
                "content",
                "math_content",
                "latex",
                "equation",
                "table_body",
                "lines",
                "spans",
            }
            or key.endswith("_content")
            or key.endswith("_caption")
            or key.endswith("_footnote")
        ):
            fragments.extend(_v2_text_fragments(item))
    return fragments


def _v2_text(item: dict) -> str:
    for key in ("text", "content", "text_content"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    fragments = _v2_text_fragments(item.get("content"))
    if fragments:
        return re.sub(r"\s+", " ", " ".join(fragments)).strip()
    return _extract_mineru_item_text(item)


def _v2_level(item: dict) -> int | None:
    sources = [item]
    if isinstance(item.get("content"), dict):
        sources.append(item["content"])
    for source in sources:
        for key in ("level", "title_level", "heading_level"):
            value = source.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                return value
    return None


def _v2_confidence(item: dict) -> float | None:
    for key in ("confidence", "score", "probability"):
        value = item.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if 0.0 <= number <= 1.0:
            return number
    return None


def _normalized_block_type(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    normalized = _VISUAL_TYPE_ALIASES.get(normalized, normalized)
    if normalized in {"text", "paragraph", "abstract"}:
        return "paragraph"
    return normalized


def _confidence_match_key(page: int, content_type: object, text: str) -> tuple | None:
    normalized_text = re.sub(r"\s+", " ", text).strip().casefold()
    if not normalized_text:
        return None
    return page, _normalized_block_type(content_type), normalized_text


def _middle_confidence_by_key(value, page_count: int) -> dict[tuple, float]:
    if not isinstance(value, dict) or not isinstance(value.get("pdf_info"), list):
        return {}
    candidates: dict[tuple, float] = {}
    ambiguous = set()
    for page_position, page in enumerate(value["pdf_info"]):
        if not isinstance(page, dict):
            continue
        page_idx = page.get("page_idx", page_position)
        if (
            isinstance(page_idx, bool)
            or not isinstance(page_idx, int)
            or not 0 <= page_idx < page_count
        ):
            continue
        blocks = page.get("preproc_blocks")
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            score = block.get("score")
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not 0.0 <= float(score) <= 1.0
            ):
                continue
            text = re.sub(
                r"\s+",
                " ",
                " ".join(_v2_text_fragments(block.get("lines"))),
            ).strip()
            key = _confidence_match_key(page_idx + 1, block.get("type"), text)
            if key is None or key in ambiguous:
                continue
            if key in candidates:
                candidates.pop(key, None)
                ambiguous.add(key)
                continue
            candidates[key] = float(score)
    return candidates


def _load_optional_middle_confidence(
    path: Path | None,
    page_count: int,
) -> dict[tuple, float]:
    if path is None:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, TypeError, UnicodeError, ValueError):
        return {}
    return _middle_confidence_by_key(value, page_count)


def _content_list_v2_to_mineru_blocks(
    content_items: list[dict],
    page_count: int,
    *,
    source: str,
    confidence_by_key: dict[tuple, float] | None = None,
) -> tuple[MinerUBlock, ...]:
    blocks = []
    used_ids = set()
    confidence_by_key = confidence_by_key or {}
    for item_index, item in enumerate(content_items):
        page = _v2_page(item, page_count)
        block_id = str(item.get("block_id") or item.get("id") or f"v2-{item_index:06d}").strip()
        if not block_id or block_id in used_ids:
            raise MinerUParserError("MinerU V2 contains missing or duplicate block_id")
        used_ids.add(block_id)
        raw_order = item.get("order", item_index)
        if isinstance(raw_order, bool) or not isinstance(raw_order, int) or raw_order < 0:
            raise MinerUParserError("MinerU V2 contains an invalid block order")
        raw_bbox = item.get("bbox")
        bbox, _warning = _normalize_bbox(raw_bbox)
        content_type = str(
            item.get("type") or item.get("content_type") or item.get("block_type") or "text"
        ).strip()
        text = _v2_text(item)
        confidence = _v2_confidence(item)
        if confidence is None:
            confidence = confidence_by_key.get(
                _confidence_match_key(page, content_type, text)
            )
        blocks.append(
            MinerUBlock(
                block_id=block_id,
                page=page,
                order=raw_order,
                content_type=content_type or "text",
                text=text,
                bbox=tuple(bbox) if bbox is not None else None,
                mineru_level=_v2_level(item),
                confidence=confidence,
                asset_id=(
                    str(item["asset_id"]).strip()
                    if isinstance(item.get("asset_id"), str) and item["asset_id"].strip()
                    else None
                ),
                source=source,
            )
        )
    return tuple(blocks)


def _link_visual_blocks(
    v2_blocks: tuple[MinerUBlock, ...],
    parsed_blocks: list[dict],
    visual_index: list[dict],
) -> tuple[MinerUBlock, ...]:
    visual_id_by_asset = {
        item["asset_id"]: item["visual_id"]
        for item in visual_index
        if isinstance(item.get("asset_id"), str)
        and isinstance(item.get("visual_id"), str)
    }
    assets_by_key: dict[tuple, list[str]] = {}
    for block in parsed_blocks:
        asset_id = block.get("asset_id")
        key = _visual_match_key(
            block.get("page"), block.get("content_type"), block.get("bbox")
        )
        if key is not None and isinstance(asset_id, str):
            assets_by_key.setdefault(key, []).append(asset_id)

    linked = []
    for block in v2_blocks:
        asset_id = block.asset_id
        if asset_id is None:
            key = _visual_match_key(block.page, block.content_type, block.bbox)
            candidates = assets_by_key.get(key, []) if key is not None else []
            if len(candidates) == 1:
                asset_id = candidates[0]
        linked.append(
            replace(
                block,
                asset_id=asset_id,
                visual_id=visual_id_by_asset.get(asset_id) if asset_id else None,
            )
        )
    return tuple(linked)


def _page_texts_to_page_list(page_texts: list[str], model=None) -> list[tuple[str, int]]:
    return [
        (text, litellm.token_counter(model=model, text=text) if text else 0)
        for text in page_texts
    ]


def _validate_mineru_content_items(content_items, backend: str) -> list[dict]:
    if not isinstance(content_items, list):
        raise MinerUParserError(f"{backend} produced content_list JSON that is not a list")
    for index, item in enumerate(content_items):
        if not isinstance(item, dict):
            raise MinerUParserError(f"{backend} produced content_list item {index} that is not an object")
    return content_items


def _parse_mineru_backend_output(
    pdf_path: str,
    backend: str,
    batch_ratio: int,
    asset_staging: str | Path | None = None,
) -> MinerUParseOutput:
    timings_ms: dict[str, float] = {}
    parse_started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="pageindex-mineru-") as temp_dir:
        try:
            completed = _run_mineru_backend(
                pdf_path,
                temp_dir,
                backend,
                batch_ratio,
                timings_ms,
            )
        except Exception as exc:
            error = MinerUParserError(f"{backend} failed to run: {exc}")
            error.mineru_timings_ms = dict(timings_ms)
            raise error from exc
        if completed.returncode != 0:
            error = MinerUParserError(
                f"{backend} failed: {completed.stderr or completed.stdout}"
            )
            error.mineru_timings_ms = dict(timings_ms)
            raise error
        return _convert_mineru_output(
            pdf_path,
            Path(temp_dir),
            backend,
            batch_ratio,
            asset_staging,
            timings_ms,
            parse_started,
        )


def _convert_mineru_output(
    pdf_path: str,
    output_dir: Path,
    backend: str,
    batch_ratio: int,
    asset_staging: str | Path | None,
    timings_ms: dict[str, float],
    parse_started: float,
) -> MinerUParseOutput:
    conversion_started = time.perf_counter()
    content_path = _find_content_list(output_dir)
    content_v2_path = _find_content_list_v2(output_dir)
    middle_path = _find_mineru_artifact(output_dir, "_middle.json")
    try:
        content_text = content_path.read_text(encoding="utf-8")
        content_v2_text = content_v2_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MinerUParserError(f"{backend} could not read content_list JSON: {exc}") from exc
    try:
        content_items = json.loads(content_text)
        content_v2_items = json.loads(content_v2_text)
    except json.JSONDecodeError as exc:
        raise MinerUParserError(f"{backend} produced invalid content_list JSON: {exc}") from exc
    content_items = _validate_mineru_content_items(content_items, backend)
    content_v2_items = _v2_content_items(content_v2_items, backend)
    try:
        page_count = _get_pdf_page_count(pdf_path)
    except Exception as exc:
        raise MinerUParserError(f"{backend} could not read PDF page count: {exc}") from exc
    confidence_by_key = _load_optional_middle_confidence(
        middle_path,
        page_count,
    )
    try:
        # Keep a failed backend attempt from leaving partial bytes in the
        # caller-owned staging directory. Publication still happens before
        # MinerU's temporary directory is removed.
        with tempfile.TemporaryDirectory(prefix="pageindex-mineru-convert-") as temp_dir:
            attempt_staging = (
                Path(temp_dir) / "_a" if asset_staging is not None else None
            )
            parsed_assets, asset_by_item_index = _build_mineru_asset_metadata(
                content_items,
                page_count=page_count,
                backend=backend,
                temp_root=output_dir,
                content_path=content_path,
                asset_staging=attempt_staging,
            )
            page_texts = _content_list_to_page_texts(content_items, page_count)
            parsed_blocks = _content_list_to_parsed_blocks(
                content_items,
                page_count,
                asset_by_item_index,
            )
            visual_index = _content_list_to_visual_index(
                content_items,
                page_count,
                backend,
                pdf_path,
                asset_by_item_index if asset_staging is not None else None,
            )
            mineru_blocks = _link_visual_blocks(
                _content_list_v2_to_mineru_blocks(
                    content_v2_items,
                    page_count,
                    source=content_v2_path.name,
                    confidence_by_key=confidence_by_key,
                ),
                parsed_blocks,
                visual_index,
            )
            output = MinerUParseOutput(
                page_texts=page_texts,
                visual_index=visual_index,
                parsed_blocks=parsed_blocks,
                parsed_assets=parsed_assets,
                mineru_blocks=mineru_blocks,
                timings_ms=dict(timings_ms),
            )
            if asset_staging is not None:
                publish_asset_staging(
                    attempt_staging,
                    asset_staging,
                    assets=parsed_assets,
                )
        output.timings_ms.update(
            {
                "mineru_output_conversion_ms": round(
                    (time.perf_counter() - conversion_started) * 1000,
                    3,
                ),
                "mineru_backend_total_ms": round(
                    (time.perf_counter() - parse_started) * 1000,
                    3,
                ),
            }
        )
        return output
    except PDFPageCountMismatchError as exc:
        error = PDFPageCountMismatchError(
            f"{backend} page count mismatch: {exc}"
        )
        error.mineru_timings_ms = dict(timings_ms)
        raise error from exc
    except PDFParserError:
        raise
    except Exception as exc:
        error = MinerUParserError(
            f"{backend} could not convert content_list JSON: {exc}"
        )
        error.mineru_timings_ms = dict(timings_ms)
        raise error from exc


def _parse_mineru_backend(pdf_path: str, backend: str, batch_ratio: int):
    return _parse_mineru_backend_output(pdf_path, backend, batch_ratio).page_texts


def _parse_mineru_with_fallback(
    pdf_path: str,
    primary_backend: str,
    fallback_backend: str,
    batch_ratio: int,
    asset_staging: str | Path | None = None,
    source_hash: str | None = None,
    batch_root: str | Path | None = None,
):
    fallback_chain = []
    fallback_reason = None
    backends = [primary_backend]
    if fallback_backend != "none" and fallback_backend not in backends:
        backends.append(fallback_backend)

    backend_errors = []
    last_timings_ms: dict[str, float] = {}
    if source_hash and batch_root:
        normalized_hash = source_hash.removeprefix("sha256:").lower()
        cached_dir = Path(batch_root) / normalized_hash
        if cached_dir.is_dir() and any(
            cached_dir.rglob("*_content_list_v2.json")
        ):
            fallback_chain.append("batch-cache")
            try:
                output = _convert_mineru_output(
                    pdf_path,
                    cached_dir,
                    primary_backend,
                    batch_ratio,
                    asset_staging,
                    {},
                    time.perf_counter(),
                )
                return (
                    output,
                    primary_backend,
                    fallback_chain,
                    "mineru-batch-cache",
                )
            except MinerUParserError as exc:
                fallback_reason = str(exc)
                last_timings_ms = dict(getattr(exc, "mineru_timings_ms", {}))
                backend_errors.append(("batch-cache", fallback_reason))
    for backend in backends:
        fallback_chain.append(backend)
        if (
            backend == "hybrid-engine"
            and fallback_backend == "pipeline"
            and "pipeline" in backends
            and _cuda_is_unavailable()
        ):
            fallback_reason = "hybrid-engine skipped because CUDA is unavailable"
            backend_errors.append((backend, fallback_reason))
            continue
        try:
            output = _parse_mineru_backend_output(
                pdf_path,
                backend,
                batch_ratio,
                asset_staging=asset_staging,
            )
            return (
                output,
                backend,
                fallback_chain,
                fallback_reason,
            )
        except PDFPageCountMismatchError as exc:
            exc.fallback_chain = list(fallback_chain)
            raise
        except MinerUParserError as exc:
            fallback_reason = str(exc)
            last_timings_ms = dict(getattr(exc, "mineru_timings_ms", {}))
            backend_errors.append((backend, fallback_reason))

    error_summary = "; ".join(f"{backend}: {error}" for backend, error in backend_errors)
    error = MinerUParserError(f"MinerU backends failed: {error_summary}")
    error.fallback_chain = list(fallback_chain)
    error.mineru_timings_ms = last_timings_ms
    raise error


_NATIVE_CROP_DPI = 200
_NATIVE_CAPTION_PREFIX_RE = re.compile(
    r"^\s*(?:figure|fig\.?|table)(?:\s|[:.)#-]|$)|^\s*[图表]",
    re.IGNORECASE,
)


def _open_native_pdf(doc):
    """Open the same PDF input for native visual extraction."""

    if isinstance(doc, BytesIO):
        position = doc.tell()
        try:
            doc.seek(0)
            source = doc.read()
        finally:
            doc.seek(position)
        return pdfium.PdfDocument(BytesIO(source))
    if isinstance(doc, (str, Path)):
        return pdfium.PdfDocument(str(doc))
    raise ValueError("native visual extraction requires a PDF path or BytesIO")


def _normalize_native_bbox(value, page_rect) -> list[float] | None:
    """Normalize an existing canonical bbox for legacy callers and tests."""

    raw_value = list(value) if isinstance(value, tuple) else value
    bbox, _warning = _normalize_bbox(raw_value)
    if bbox is None:
        return None
    coordinates = [float(item) for item in bbox]
    if not all(math.isfinite(item) for item in coordinates):
        return None
    left, top, right, bottom = coordinates
    if left >= right or top >= bottom:
        return None
    if (
        left < float(page_rect.x0)
        or top < float(page_rect.y0)
        or right > float(page_rect.x1)
        or bottom > float(page_rect.y1)
    ):
        return None
    return [round(item, 3) for item in coordinates]


def _pdfium_text_lines(page, geometry: PdfiumPageGeometry) -> list[dict]:
    """Extract deterministic text-object candidates in the native coordinate frame."""

    lines = []
    text_page = page.get_textpage()
    try:
        objects = page.get_objects(
            filter=[pdfium_raw.FPDF_PAGEOBJ_TEXT],
            textpage=text_page,
        )
        for line_index, text_object in enumerate(objects):
            try:
                text = text_object.extract().strip()
                bbox = canonical_bbox_from_pdfium(
                    text_object.get_bounds(),
                    geometry,
                )
            except Exception:
                continue
            if not text or bbox is None:
                continue
            lines.append(
                {
                    "text": text,
                    "bbox": bbox,
                    "block_index": 0,
                    "line_index": line_index,
                }
            )
    finally:
        text_page.close()
    return lines


def _native_horizontal_match(first_bbox, second_bbox) -> bool:
    first_left, _first_top, first_right, _first_bottom = first_bbox
    second_left, _second_top, second_right, _second_bottom = second_bbox
    overlap = min(first_right, second_right) - max(first_left, second_left)
    if overlap > 0:
        return True
    first_center = (first_left + first_right) / 2
    second_center = (second_left + second_right) / 2
    return abs(first_center - second_center) <= max(
        first_right - first_left,
        second_right - second_left,
    ) * 0.25


def _native_same_text_column(first_bbox, second_bbox) -> bool:
    """Allow captions whose line box sits beside, rather than over, an image."""

    first_left, _first_top, first_right, _first_bottom = first_bbox
    second_left, _second_top, second_right, _second_bottom = second_bbox
    first_center = (first_left + first_right) / 2
    second_center = (second_left + second_right) / 2
    return abs(first_center - second_center) <= max(
        first_right - first_left,
        second_right - second_left,
    )


def _native_caption_candidates(lines: list[dict]) -> list[dict]:
    candidates = []
    for line_index, line in enumerate(lines):
        if not _NATIVE_CAPTION_PREFIX_RE.match(line["text"]):
            continue
        caption_lines = [line]
        previous = line
        for following in lines[line_index + 1 :]:
            if following["block_index"] != line["block_index"]:
                break
            if following["line_index"] != previous["line_index"] + 1:
                break
            if _NATIVE_CAPTION_PREFIX_RE.match(following["text"]):
                break
            previous_bbox = previous["bbox"]
            following_bbox = following["bbox"]
            line_height = max(previous_bbox[3] - previous_bbox[1], 1.0)
            if following_bbox[1] - previous_bbox[3] > max(6.0, line_height * 1.75):
                break
            if not _native_horizontal_match(previous_bbox, following_bbox):
                break
            caption_lines.append(following)
            previous = following
        candidates.append(
            {
                "text": " ".join(item["text"] for item in caption_lines),
                "bbox": [
                    min(item["bbox"][0] for item in caption_lines),
                    min(item["bbox"][1] for item in caption_lines),
                    max(item["bbox"][2] for item in caption_lines),
                    max(item["bbox"][3] for item in caption_lines),
                ],
            }
        )
    return candidates


def _native_caption_for_bbox(image_bbox, lines: list[dict]) -> str:
    candidates = _native_caption_candidates(lines)
    if not candidates:
        return ""

    below = []
    above = []
    same_column_matches = []
    image_top, image_bottom = image_bbox[1], image_bbox[3]
    for candidate in candidates:
        left, top, right, bottom = candidate["bbox"]
        horizontal_match = _native_horizontal_match(image_bbox, candidate["bbox"])
        same_column = _native_same_text_column(image_bbox, candidate["bbox"])
        if not horizontal_match and not same_column:
            continue
        if top >= image_bottom:
            below.append((top - image_bottom, left, candidate["text"]))
        elif bottom <= image_top:
            above.append((image_top - bottom, left, candidate["text"]))
        else:
            same_column_matches.append(
                (
                    abs((top + bottom) / 2 - (image_top + image_bottom) / 2),
                    left,
                    candidate["text"],
                )
            )
    for candidates_in_position in (below, above, same_column_matches):
        if candidates_in_position:
            candidates_in_position.sort(key=lambda item: (item[0], item[1], item[2]))
            return candidates_in_position[0][2]
    return ""


def _render_native_crop(page, bbox, destination: Path) -> None:
    """Render and crop a canonical page region using PDFium."""

    geometry = PdfiumPageGeometry.from_page(page)
    if pdfium_bbox_from_canonical(bbox, geometry) is None:
        raise ValueError("native crop bbox is outside the PDFium page")
    scale = _NATIVE_CROP_DPI / 72.0
    bitmap = page.render(
        scale=scale,
        rotation=geometry.rotation,
        fill_color=(255, 255, 255, 255),
    )
    try:
        image = bitmap.to_pil().convert("RGB")
        left, top, right, bottom = bbox
        pixel_box = (
            max(0, int(math.floor(left * scale))),
            max(0, int(math.floor(top * scale))),
            min(image.width, int(math.ceil(right * scale))),
            min(image.height, int(math.ceil(bottom * scale))),
        )
        if pixel_box[2] <= pixel_box[0] or pixel_box[3] <= pixel_box[1]:
            raise ValueError("native crop bbox rendered to an empty image")
        destination.parent.mkdir(parents=True, exist_ok=True)
        image.crop(pixel_box).save(destination, format="PNG")
    finally:
        bitmap.close()


def _pdfium_object_bbox(image_object) -> tuple[float, float, float, float] | None:
    """Return an image object's page-space bbox, including Form transforms."""

    try:
        matrix = image_object.get_matrix()
        container = getattr(image_object, "container", None)
        while container is not None:
            matrix = matrix.multiply(container.get_matrix())
            container = getattr(container, "container", None)
        return matrix.on_rect(0.0, 0.0, 1.0, 1.0)
    except Exception:
        return None


def _native_parsed_blocks(
    page_list: list[tuple[str, int]],
    visual_index: list[dict],
) -> list[dict]:
    """Keep native text blocks and add ordered image blocks per page."""

    blocks = _page_list_to_parsed_blocks(page_list)
    page_orders = {page: 1 for page in range(1, len(page_list) + 1)}
    for visual in visual_index:
        page = visual["page"]
        page_orders[page] = page_orders.get(page, 1) + 1
        block = {
            "page": page,
            "block_id": f"p{page:04d}-b{page_orders[page]:04d}",
            "content_type": "image",
            "text": visual.get("caption", ""),
            "bbox": visual["bbox"],
        }
        asset_id = visual.get("asset_id")
        if isinstance(asset_id, str) and asset_id:
            block["asset_id"] = asset_id
        blocks.append(block)
    blocks.sort(key=lambda item: (item["page"], item["block_id"]))
    return blocks


def _extract_native_visuals(
    doc,
    *,
    page_count: int,
    asset_staging: str | Path | None,
) -> tuple[list[dict], list[dict], dict[str, int | float]]:
    """Extract native image visuals and publish assets transactionally."""

    extraction_started = time.perf_counter()
    visual_index = []
    parsed_assets = []
    extracted_count = 0
    invalid_bbox_count = 0
    seen_bboxes = set()

    with tempfile.TemporaryDirectory(prefix="pageindex-native-") as temp_dir:
        attempt_staging = Path(temp_dir) / "_a" if asset_staging is not None else None
        if attempt_staging is not None:
            attempt_staging.mkdir(parents=True, exist_ok=True)
        document = _open_native_pdf(doc)
        try:
            for page_idx, page in enumerate(document):
                if page_idx >= page_count:
                    break
                geometry = PdfiumPageGeometry.from_page(page)
                text_lines = _pdfium_text_lines(page, geometry)
                for image_object in page.get_objects(
                    filter=[pdfium_raw.FPDF_PAGEOBJ_IMAGE],
                ):
                    extracted_count += 1
                    object_bbox = _pdfium_object_bbox(image_object)
                    bbox = canonical_bbox_from_pdfium(
                        object_bbox,
                        geometry,
                    )
                    if bbox is None:
                        invalid_bbox_count += 1
                        continue
                    bbox_key = (page_idx + 1, tuple(bbox))
                    if bbox_key in seen_bboxes:
                        continue
                    seen_bboxes.add(bbox_key)
                    visual_number = len(visual_index) + 1
                    page_number = page_idx + 1
                    caption = _native_caption_for_bbox(bbox, text_lines)
                    asset_id = stable_asset_id(
                        "native-pdf",
                        page=page_number,
                        item_index=visual_number - 1,
                        content_type="image",
                        bbox=bbox,
                    )
                    warnings = []
                    if asset_staging is None:
                        metadata = unavailable_asset_metadata(
                            asset_id,
                            content_type="image",
                            page=page_number,
                            bbox=bbox,
                            reason="asset_staging_not_configured",
                        )
                        warnings.append("asset_staging_not_configured")
                    else:
                        crop_path = attempt_staging / f"native-v{visual_number:04d}.png"
                        try:
                            _render_native_crop(page, bbox, crop_path)
                            metadata = stage_asset(
                                crop_path,
                                attempt_staging,
                                asset_id,
                                content_type="image",
                                page=page_number,
                                bbox=bbox,
                                metadata={
                                    "source_backend": "native",
                                    "caption": caption,
                                },
                            )
                        except Exception:
                            metadata = unavailable_asset_metadata(
                                asset_id,
                                content_type="image",
                                page=page_number,
                                bbox=bbox,
                                reason="native_asset_staging_failed",
                            )
                            warnings.append("native_asset_staging_failed")
                    metadata["source_backend"] = "native"
                    metadata["caption"] = caption
                    parsed_assets.append(metadata)
                    visual = {
                        "visual_id": f"v{visual_number:04d}",
                        "type": "image",
                        "page": page_number,
                        "page_idx": page_idx,
                        "bbox": bbox,
                        "caption": caption,
                        "footnote": "",
                        "text": "",
                        "table_body": "",
                        "latex": "",
                        "source_backend": "native",
                        "img_path": metadata.get("relative_path"),
                        "needs_vlm": True,
                        "search_text": _build_search_text("image", caption),
                        "warnings": warnings,
                        "asset_id": asset_id,
                    }
                    visual_index.append(visual)
        finally:
            try:
                document.close()
            except Exception:
                pass

        if asset_staging is not None:
            write_asset_manifest(attempt_staging, parsed_assets)
            publish_asset_staging(
                attempt_staging,
                asset_staging,
                assets=parsed_assets,
            )

    available_count = sum(1 for asset in parsed_assets if asset.get("available") is True)
    diagnostics = {
        "native_visual_extracted_count": extracted_count,
        "native_visual_deduplicated_count": len(visual_index),
        "native_visual_invalid_bbox_count": invalid_bbox_count,
        "native_asset_available_count": available_count,
        "native_asset_unavailable_count": len(parsed_assets) - available_count,
        "native_visual_extraction_ms": round(
            (time.perf_counter() - extraction_started) * 1000,
            3,
        ),
    }
    return visual_index, parsed_assets, diagnostics


def parse_native_pdf_pages(
    doc,
    model=None,
    asset_staging: str | Path | None = None,
) -> PDFParseResult:
    page_list = get_page_tokens(doc, model=model)
    visual_index, parsed_assets, native_diagnostics = _extract_native_visuals(
        doc,
        page_count=len(page_list),
        asset_staging=asset_staging,
    )
    parsed_blocks = _native_parsed_blocks(page_list, visual_index)
    return PDFParseResult(
        page_list=page_list,
        pages=_page_list_to_pages(page_list),
        parser_info={
            "parser": "native",
            "parser_backend": "native",
            "fallback_chain": ["native"],
            "fallback_reason": None,
            **native_diagnostics,
        },
        visual_index=visual_index,
        parsed_blocks=parsed_blocks,
        parsed_assets=parsed_assets,
    )


def parse_pdf_pages(doc, model=None, pdf_parser=None, logger=None, source_hash=None, mineru_batch_root=None, **kwargs) -> PDFParseResult:
    parser = validate_pdf_parser(pdf_parser)
    mineru_backend = validate_mineru_backend(kwargs.get("mineru_backend"))
    mineru_fallback_backend = validate_mineru_fallback_backend(kwargs.get("mineru_fallback_backend"))
    fallback_parser = validate_fallback_parser(kwargs.get("fallback_parser"))
    batch_ratio = validate_mineru_hybrid_batch_ratio(kwargs.get("mineru_hybrid_batch_ratio"))
    asset_staging = kwargs.get("parsed_asset_staging")
    upload_write_ms = kwargs.get("upload_write_ms")

    def _timings_for(output: MinerUParseOutput, started: float) -> dict[str, float]:
        timings_ms = dict(output.timings_ms)
        if isinstance(upload_write_ms, (int, float)) and not isinstance(
            upload_write_ms, bool
        ):
            timings_ms["upload_write_ms"] = round(float(upload_write_ms), 3)
        timings_ms["mineru_parse_result_ms"] = round(
            (time.perf_counter() - started) * 1000,
            3,
        )
        return timings_ms

    if parser == "native":
        return parse_native_pdf_pages(
            doc,
            model=model,
            asset_staging=asset_staging,
        )

    if parser == "mineru":
        _ensure_mineru_available(doc)
        parse_started = time.perf_counter()
        output, parser_backend, fallback_chain, fallback_reason = _parse_mineru_with_fallback(
            str(doc),
            mineru_backend,
            mineru_fallback_backend,
            batch_ratio,
            asset_staging=asset_staging,
            source_hash=source_hash,
            batch_root=mineru_batch_root,
        )
        token_started = time.perf_counter()
        page_list = _page_texts_to_page_list(output.page_texts, model=model)
        timings_ms = _timings_for(output, parse_started)
        timings_ms["mineru_page_token_count_ms"] = round(
            (time.perf_counter() - token_started) * 1000,
            3,
        )
        return PDFParseResult(
            page_list=page_list,
            pages=_page_list_to_pages(page_list),
            parser_info={
                "parser": "mineru",
                "parser_backend": parser_backend,
                "fallback_chain": fallback_chain,
                "fallback_reason": fallback_reason,
                "timings_ms": timings_ms,
            },
            visual_index=output.visual_index,
            parsed_blocks=output.parsed_blocks,
            parsed_assets=output.parsed_assets,
            mineru_blocks=output.mineru_blocks,
        )

    try:
        _ensure_mineru_available(doc)
        parse_started = time.perf_counter()
        output, backend, chain, reason = _parse_mineru_with_fallback(
            str(doc),
            mineru_backend,
            mineru_fallback_backend,
            batch_ratio,
            asset_staging=asset_staging,
        )
        token_started = time.perf_counter()
        page_list = _page_texts_to_page_list(output.page_texts, model=model)
        timings_ms = _timings_for(output, parse_started)
        timings_ms["mineru_page_token_count_ms"] = round(
            (time.perf_counter() - token_started) * 1000,
            3,
        )
        return PDFParseResult(
            page_list=page_list,
            pages=_page_list_to_pages(page_list),
            parser_info={
                "parser": "mineru",
                "parser_backend": backend,
                "fallback_chain": chain,
                "fallback_reason": reason,
                "timings_ms": timings_ms,
            },
            visual_index=output.visual_index,
            parsed_blocks=output.parsed_blocks,
            parsed_assets=output.parsed_assets,
            mineru_blocks=output.mineru_blocks,
        )
    except PDFParserError as exc:
        _log_parser_warning(logger, str(exc))
        mineru_timings_ms = dict(getattr(exc, "mineru_timings_ms", {}))
        if isinstance(upload_write_ms, (int, float)) and not isinstance(
            upload_write_ms, bool
        ):
            mineru_timings_ms["upload_write_ms"] = round(float(upload_write_ms), 3)
        if mineru_timings_ms and logger:
            logger.info({"mineru_timings_ms": mineru_timings_ms})
        native = parse_native_pdf_pages(
            doc,
            model=model,
            asset_staging=asset_staging,
        )
        mineru_chain = getattr(exc, "fallback_chain", None)
        if mineru_chain is None:
            mineru_chain = [mineru_backend]
            if mineru_fallback_backend != "none" and mineru_fallback_backend not in mineru_chain:
                mineru_chain.append(mineru_fallback_backend)
        native.parser_info["fallback_chain"] = [*mineru_chain, fallback_parser]
        native.parser_info["fallback_reason"] = str(exc)
        if mineru_timings_ms:
            native.parser_info["mineru_timings_ms"] = mineru_timings_ms
        return native

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from copy import deepcopy
from pathlib import Path

from .analyzer import normalize_search_text


SEARCH_SCHEMA_VERSION = 3
LEGACY_SEARCH_SCHEMA_VERSIONS = frozenset({1, 2})
SEMANTIC_SEARCH_SCHEMA_VERSIONS = frozenset({2, 3})
SEARCH_REVISION_RECIPE_VERSION = 1
_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_EMBEDDING_TEXT_SEPARATOR = "\n\n"
_SECRET_RECIPE_KEY_RE = re.compile(
    r"(?:api[_-]?key|secret|token|password|credential)",
    re.IGNORECASE,
)
_RECIPE_SECRET_KEY_EXCEPTIONS = {
    "api_key_env",
    "credential_env",
    "password_env",
    "token_env",
}


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _validate_doc_id(doc_id: object) -> str:
    if not isinstance(doc_id, str) or not _DOC_ID_RE.fullmatch(doc_id):
        raise ValueError("doc_id must be a safe filename component")
    return doc_id


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n\n".join(part for item in value if (part := _text(item)))
    return str(value).strip()


def _normalize_embedding_text(value: object) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", _text(value))).strip()


def _canonical_embedding_text(
    title_path: object,
    title: object,
    evidence: object,
) -> str:
    if isinstance(title_path, list):
        normalized_path = " > ".join(
            part for item in title_path if (part := _normalize_embedding_text(item))
        )
    else:
        normalized_path = _normalize_embedding_text(title_path)
    return _EMBEDDING_TEXT_SEPARATOR.join(
        part
        for part in (
            normalized_path,
            _normalize_embedding_text(title),
            _normalize_embedding_text(evidence),
        )
        if part
    )


def source_content_hash(path: str | Path) -> str:
    """Hash the original source bytes without decoding or normalization."""
    with Path(path).open("rb") as source:
        digest = hashlib.sha256(source.read()).hexdigest()
    return f"sha256:{digest}"


def _recipe_without_secrets(value: object) -> object:
    if isinstance(value, dict):
        cleaned = {}
        for key in sorted(value, key=lambda item: str(item)):
            key_text = str(key)
            key_name = key_text.casefold()
            if (
                key_name not in _RECIPE_SECRET_KEY_EXCEPTIONS
                and _SECRET_RECIPE_KEY_RE.search(key_name)
            ):
                continue
            cleaned[key_text] = _recipe_without_secrets(value[key])
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_recipe_without_secrets(item) for item in value]
    return value


def index_recipe_fingerprint(recipe: object) -> str:
    """Fingerprint an index recipe without retaining any credential values."""
    return _canonical_hash(_recipe_without_secrets(recipe))


def _children(node: dict) -> list[dict]:
    children = node.get("nodes") or []
    if not isinstance(children, list):
        raise TypeError("node children must be a list")
    if not all(isinstance(child, dict) for child in children):
        raise TypeError("node children must contain objects")
    return children


def _flatten_structure(structure: object) -> list[dict]:
    if isinstance(structure, dict):
        roots = [structure]
    elif isinstance(structure, list):
        roots = structure
    else:
        raise TypeError("document structure must be a list or object")
    if not all(isinstance(root, dict) for root in roots):
        raise TypeError("document structure must contain objects")

    flattened: list[dict] = []

    def visit(node: dict, parent_id: str | None, depth: int, path: list[str]) -> None:
        title = _text(node.get("title"))
        title_path = [*path, title]
        flattened.append(
            {
                "source": node,
                "parent_id": parent_id,
                "depth": depth,
                "title_path": title_path,
            }
        )
        node_id = node.get("node_id")
        for child in _children(node):
            visit(child, node_id, depth + 1, title_path)

    for root in roots:
        visit(root, None, 0, [])
    return flattened


def _page_number(page: dict) -> int | None:
    value = page.get("page")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _pdf_leaf_segments(node: dict, pages: object) -> list[dict]:
    start = node.get("start_index")
    end = node.get("end_index")
    matching_pages = []
    if (
        isinstance(pages, list)
        and isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
    ):
        matching_pages = sorted(
            (
                page
                for page in pages
                if isinstance(page, dict)
                and (number := _page_number(page)) is not None
                and start <= number <= end
            ),
            key=lambda page: page["page"],
        )

    raw_segments = [
        (page["page"], _text(page.get("content")))
        for page in matching_pages
        if _text(page.get("content"))
    ]
    if not matching_pages:
        fallback = _text(node.get("text"))
        if fallback:
            raw_segments = [(start if isinstance(start, int) else 1, fallback)]

    segments = []
    offset = 0
    for page, text in raw_segments:
        if segments:
            offset += 2
        segments.append(
            {
                "text": text,
                "page": page,
                "char_start": offset,
                "char_end": offset + len(text),
            }
        )
        offset += len(text)
    return segments


def _mineru_direct_leaf_segments(node: dict) -> list[dict]:
    """Use deterministic MinerU direct text without widening evidence pages."""

    text = _text(node.get("text"))
    page = node.get("start_index")
    if not text or isinstance(page, bool) or not isinstance(page, int) or page < 1:
        return []
    return [{"text": text, "page": page, "char_start": 0, "char_end": len(text)}]


def _normalize_markdown_text(value: object) -> str:
    normalized = normalize_search_text(value).strip()
    return re.sub(r"(?m)^#{1,6}(?=\s)", "#", normalized)


def _markdown_leaf_segments(node: dict, line_end: int | None) -> list[dict]:
    text = _normalize_markdown_text(node.get("text"))
    line_start = node.get("line_num")
    if not text:
        return []
    return [
        {
            "text": text,
            "line_start": line_start,
            "line_end": line_end,
            "char_start": 0,
            "char_end": len(text),
        }
    ]


def _joined_leaf_text(segments: list[dict]) -> str:
    return "\n\n".join(segment["text"] for segment in segments)


def _joined_visual_refs(node: dict, visual_by_id: dict[str, dict]) -> list[dict]:
    direct_refs = node.get("visual_refs") or []
    if not isinstance(direct_refs, list):
        raise TypeError("visual_refs must be a list")

    joined = []
    for ref in direct_refs:
        if not isinstance(ref, dict):
            raise TypeError("visual_refs must contain objects")
        visual_id = ref.get("visual_id")
        metadata = visual_by_id.get(str(visual_id), {})
        joined.append(deepcopy({**metadata, **ref}))
    return joined


def _visual_text(visual_refs: list[dict], leaf_text: str) -> str:
    normalized_leaf = normalize_search_text(leaf_text)
    parts = []
    for ref in visual_refs:
        for field in ("caption", "footnote", "text", "table_body", "latex"):
            value = _text(ref.get(field))
            normalized = normalize_search_text(value)
            if value and normalized and normalized not in normalized_leaf:
                parts.append(value)
    return "\n\n".join(parts)


def _document_evidence(doc_id: str, document: dict, flattened: list[dict]) -> dict:
    roots = [item for item in flattened if item["parent_id"] is None]
    visual_types = Counter()
    visual_pages = set()
    visual_index = document.get("visual_index") or []
    if not isinstance(visual_index, list):
        raise TypeError("visual_index must be a list")
    for visual in visual_index:
        if not isinstance(visual, dict):
            continue
        visual_type = _text(visual.get("type")).casefold()
        if visual_type:
            visual_types[visual_type] += 1
        page = visual.get("page")
        if isinstance(page, int) and not isinstance(page, bool) and page > 0:
            visual_pages.add(page)

    return {
        "doc_id": doc_id,
        "doc_name": _text(document.get("doc_name")),
        "doc_type": _text(document.get("type")).casefold(),
        "doc_description": _text(document.get("doc_description")),
        "root_titles": [_text(item["source"].get("title")) for item in roots],
        "root_summaries": [
            _text(item["source"].get("summary") or item["source"].get("prefix_summary"))
            for item in roots
        ],
        "visual_types": dict(sorted(visual_types.items())),
        "visual_pages": sorted(visual_pages),
    }


def build_search_sidecar(
    doc_id: str,
    document: dict,
    *,
    source_hash: str | None = None,
) -> dict:
    if not isinstance(document, dict):
        raise TypeError("document must be an object")
    _validate_doc_id(doc_id)

    flattened = _flatten_structure(document.get("structure", []))
    doc_type = _text(document.get("type")).casefold()
    if doc_type not in {"pdf", "md"}:
        raise ValueError("document type must be pdf or md")

    visual_index = document.get("visual_index") or []
    uses_mineru_direct_text = (
        doc_type == "pdf"
        and isinstance(document.get("parser_info"), dict)
        and document["parser_info"].get("tree_builder") == "mineru_flash_hierarchy"
    )
    visual_by_id = {
        str(item["visual_id"]): item
        for item in visual_index
        if isinstance(item, dict) and item.get("visual_id") is not None
    }
    line_count = document.get("line_count")
    nodes = []
    for index, item in enumerate(flattened):
        source = item["source"]
        children = _children(source)
        line_end = None
        if doc_type == "md":
            next_line = (
                flattened[index + 1]["source"].get("line_num")
                if index + 1 < len(flattened)
                else None
            )
            if isinstance(next_line, int) and not isinstance(next_line, bool):
                line_end = next_line - 1
            else:
                line_end = line_count

        if children:
            leaf_segments = []
        elif doc_type == "pdf":
            leaf_segments = (
                _mineru_direct_leaf_segments(source)
                if uses_mineru_direct_text
                else _pdf_leaf_segments(source, document.get("pages"))
            )
        else:
            leaf_segments = _markdown_leaf_segments(source, line_end)

        leaf_text = _joined_leaf_text(leaf_segments)
        visual_refs = _joined_visual_refs(source, visual_by_id)
        record = {
            "doc_id": doc_id,
            "node_id": source.get("node_id"),
            "parent_id": item["parent_id"],
            "depth": item["depth"],
            "title_path": item["title_path"],
            "title_path_text": " > ".join(item["title_path"]),
            "title": _text(source.get("title")),
            "summary": _text(source.get("summary") or source.get("prefix_summary")),
            "visual_summary": _text(source.get("visual_summary")),
            "visual_text": _visual_text(visual_refs, leaf_text),
            "leaf_text": leaf_text,
            "leaf_segments": leaf_segments,
            "visual_refs": visual_refs,
        }
        row_kind = "branch" if children else "leaf"
        record["row_kind"] = row_kind
        record["embedding_text"] = _canonical_embedding_text(
            item["title_path"],
            source.get("title"),
            record["summary"] if row_kind == "branch" else leaf_text,
        )
        record["embedding_text_hash"] = _sha256_text(record["embedding_text"])
        if not (
            record["summary"]
            or record["embedding_text"]
            or record["visual_summary"]
            or record["title"]
            or record["title_path_text"]
            or record["leaf_text"]
        ):
            continue
        if doc_type == "pdf":
            if "start_index" in source:
                record["start_index"] = source.get("start_index")
            if "end_index" in source:
                record["end_index"] = source.get("end_index")
        else:
            if "line_num" in source:
                record["line_start"] = source.get("line_num")
            if line_end is not None:
                record["line_end"] = line_end
        nodes.append(record)

    document_record = _document_evidence(doc_id, document, flattened)
    if source_hash is None:
        source_hash = document.get("source_content_hash")
    if source_hash is None:
        schema_version = 2
        revision_payload = {"document": document_record, "nodes": nodes}
    else:
        _validate_hash(source_hash, "source_content_hash")
        schema_version = SEARCH_SCHEMA_VERSION
        revision_payload = {
            "revision_recipe": SEARCH_REVISION_RECIPE_VERSION,
            "source_content_hash": source_hash,
            "document": document_record,
            "nodes": nodes,
        }
    document_revision = _canonical_hash(revision_payload)
    for node in nodes:
        node["content_hash"] = _canonical_hash(node)

    sidecar = {
        "schema_version": schema_version,
        "doc_id": doc_id,
        "document_revision": document_revision,
        "document": document_record,
        "nodes": nodes,
    }
    if schema_version == SEARCH_SCHEMA_VERSION:
        sidecar["revision_recipe"] = SEARCH_REVISION_RECIPE_VERSION
        sidecar["source_content_hash"] = source_hash
    sidecar["content_hash"] = _canonical_hash(sidecar)
    validate_search_sidecar(sidecar)
    return sidecar


def _evidence_locators(node: dict) -> list[dict]:
    locator_keys = ("page", "line_start", "line_end", "char_start", "char_end")
    return [
        {key: segment[key] for key in locator_keys if key in segment}
        for segment in node.get("leaf_segments", [])
    ]


def build_semantic_rows(sidecars: list[dict]) -> list[dict]:
    """Return deterministic semantic routing/evidence rows for v2/v3 sidecars."""
    rows = []
    for sidecar in sorted(sidecars, key=lambda item: item["doc_id"]):
        validate_search_sidecar(sidecar)
        if sidecar["schema_version"] not in SEMANTIC_SEARCH_SCHEMA_VERSIONS:
            raise ValueError("semantic rows require a v2 or v3 search sidecar")
        revision = sidecar["document_revision"]
        nodes = sidecar["nodes"]
        child_ids = {}
        for node in nodes:
            parent_id = node.get("parent_id")
            if parent_id is not None:
                child_ids.setdefault(parent_id, []).append(node["node_id"])
        for node in sorted(nodes, key=lambda item: item["node_id"]):
            row = {
                "doc_id": sidecar["doc_id"],
                "node_id": node["node_id"],
                "row_kind": node["row_kind"],
                "revision": revision,
                "document_revision": revision,
                "title_path": deepcopy(node["title_path"]),
                "title_path_text": node["title_path_text"],
                "parent_id": node["parent_id"],
                "child_ids": sorted(child_ids.get(node["node_id"], [])),
                "depth": node["depth"],
                "evidence_locators": _evidence_locators(node),
                "embedding_text": node["embedding_text"],
                "embedding_text_hash": node["embedding_text_hash"],
            }
            for key in ("start_index", "end_index", "line_start", "line_end"):
                if key in node:
                    row[key] = node[key]
            rows.append(row)
    return rows


def build_document_semantic_rows(sidecars: list[dict]) -> list[dict]:
    """Return one deterministic, content-free identity row per document.

    The document row intentionally carries only the text recipe needed while
    building a derived dense index.  The row registry written by the dense
    index drops ``embedding_text`` before persistence, so document metadata is
    never exposed through the candidate-search contract.
    """
    rows = []
    for sidecar in sorted(sidecars, key=lambda item: item["doc_id"]):
        validate_search_sidecar(sidecar)
        if sidecar["schema_version"] not in SEMANTIC_SEARCH_SCHEMA_VERSIONS:
            raise ValueError("semantic rows require a v2 or v3 search sidecar")
        document = sidecar["document"]
        parts = []
        for key in ("doc_name", "doc_description"):
            value = document.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
        for key in ("root_titles", "root_summaries"):
            values = document.get(key) or []
            if isinstance(values, list):
                parts.extend(
                    value.strip()
                    for value in values
                    if isinstance(value, str) and value.strip()
                )
        embedding_text = _EMBEDDING_TEXT_SEPARATOR.join(parts)
        rows.append(
            {
                "doc_id": sidecar["doc_id"],
                "row_kind": "document",
                "granularity": "document",
                "revision": sidecar["document_revision"],
                "document_revision": sidecar["document_revision"],
                "embedding_text": embedding_text,
                "embedding_text_hash": _sha256_text(embedding_text),
            }
        )
    return rows


def _validate_span(record: dict, start_key: str, end_key: str) -> None:
    has_start = start_key in record
    has_end = end_key in record
    if has_start != has_end:
        raise ValueError(f"{start_key} and {end_key} must appear together")
    if not has_start:
        return
    start = record[start_key]
    end = record[end_key]
    if (
        isinstance(start, bool)
        or not isinstance(start, int)
        or isinstance(end, bool)
        or not isinstance(end, int)
        or start < 1
        or end < start
    ):
        raise ValueError(f"invalid {start_key}/{end_key} span")


def _validate_hash(value: object, name: str) -> None:
    if not isinstance(value, str) or not _HASH_RE.fullmatch(value):
        raise ValueError(f"invalid {name}")


def validate_search_sidecar(sidecar: dict) -> None:
    if not isinstance(sidecar, dict):
        raise TypeError("sidecar must be an object")
    schema_version = sidecar.get("schema_version")
    if schema_version not in {SEARCH_SCHEMA_VERSION, *LEGACY_SEARCH_SCHEMA_VERSIONS}:
        raise ValueError("unsupported search sidecar schema")

    if schema_version == SEARCH_SCHEMA_VERSION:
        if sidecar.get("revision_recipe") != SEARCH_REVISION_RECIPE_VERSION:
            raise ValueError("unsupported search sidecar revision recipe")
        _validate_hash(sidecar.get("source_content_hash"), "source_content_hash")

    doc_id = _validate_doc_id(sidecar.get("doc_id"))
    _validate_hash(sidecar.get("document_revision"), "document_revision")
    _validate_hash(sidecar.get("content_hash"), "content_hash")

    document = sidecar.get("document")
    if not isinstance(document, dict):
        raise TypeError("sidecar document must be an object")
    if document.get("doc_id") != doc_id:
        raise ValueError("document doc_id does not match sidecar")
    doc_type = document.get("doc_type")
    if doc_type not in {"pdf", "md"}:
        raise ValueError("document doc_type must be pdf or md")

    nodes = sidecar.get("nodes")
    if not isinstance(nodes, list):
        raise TypeError("sidecar nodes must be a list")

    node_by_id = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise TypeError("sidecar nodes must contain objects")
        node_id = node.get("node_id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError("node_id is required")
        if node_id in node_by_id:
            raise ValueError(f"duplicate node_id: {node_id}")
        if node.get("doc_id") != doc_id:
            raise ValueError("node doc_id does not match sidecar")
        depth = node.get("depth")
        if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
            raise ValueError("node depth must be a non-negative integer")
        _validate_span(node, "start_index", "end_index")
        _validate_span(node, "line_start", "line_end")
        _validate_hash(node.get("content_hash"), "node content_hash")
        if not isinstance(node.get("leaf_segments"), list):
            raise TypeError("leaf_segments must be a list")
        if not isinstance(node.get("visual_refs"), list):
            raise TypeError("visual_refs must be a list")
        node_by_id[node_id] = node

    parent_ids = {
        node["parent_id"] for node in nodes if node.get("parent_id") is not None
    }
    for node in nodes:
        parent_id = node.get("parent_id")
        if parent_id is None:
            if node["depth"] != 0:
                raise ValueError("root nodes must have depth zero")
        else:
            if not isinstance(parent_id, str) or parent_id not in node_by_id:
                raise ValueError(f"invalid parent_id: {parent_id}")
            if parent_id == node["node_id"]:
                raise ValueError("node cannot be its own parent")
            if node_by_id[parent_id]["depth"] + 1 != node["depth"]:
                raise ValueError("node depth does not match parent")

        leaf_text = node.get("leaf_text")
        if not isinstance(leaf_text, str):
            raise TypeError("leaf_text must be a string")
        segments = node["leaf_segments"]
        if node["node_id"] in parent_ids and (segments or leaf_text):
            raise ValueError("parent node must not contain leaf evidence")

        if doc_type == "pdf":
            if "line_start" in node or "line_end" in node:
                raise ValueError("PDF node cannot contain line locators")
        elif "start_index" in node or "end_index" in node:
            raise ValueError("Markdown node cannot contain page locators")

        expected_char_start = 0
        for segment in segments:
            if not isinstance(segment, dict):
                raise TypeError("leaf_segments must contain objects")
            text = segment.get("text")
            if not isinstance(text, str):
                raise TypeError("leaf segment text must be a string")
            char_start = segment.get("char_start")
            char_end = segment.get("char_end")
            if (
                isinstance(char_start, bool)
                or not isinstance(char_start, int)
                or isinstance(char_end, bool)
                or not isinstance(char_end, int)
                or char_start < 0
                or char_start != expected_char_start
                or char_end != char_start + len(text)
            ):
                raise ValueError("invalid leaf segment character span")

            if doc_type == "pdf":
                if (
                    "page" not in segment
                    or "line_start" in segment
                    or "line_end" in segment
                    or "start_index" not in node
                    or "end_index" not in node
                ):
                    raise ValueError("invalid PDF segment locator")
                page = segment["page"]
                if (
                    isinstance(page, bool)
                    or not isinstance(page, int)
                    or not node["start_index"] <= page <= node["end_index"]
                ):
                    raise ValueError("invalid PDF segment page bounds")
            else:
                if (
                    "page" in segment
                    or "line_start" not in segment
                    or "line_end" not in segment
                ):
                    raise ValueError("invalid Markdown segment locator")
                _validate_span(segment, "line_start", "line_end")
                if (
                    "line_start" not in node
                    or "line_end" not in node
                    or segment["line_start"] < node["line_start"]
                    or segment["line_end"] > node["line_end"]
                ):
                    raise ValueError("invalid Markdown segment line bounds")
            expected_char_start = char_end + 2

        if leaf_text != _joined_leaf_text(segments):
            raise ValueError("leaf_text must be reconstructed from leaf_segments")

    nodes_without_hashes = []
    for node in nodes:
        node_without_hash = {
            key: value for key, value in node.items() if key != "content_hash"
        }
        if node["content_hash"] != _canonical_hash(node_without_hash):
            raise ValueError("node content_hash mismatch")
        nodes_without_hashes.append(node_without_hash)

    if schema_version in SEMANTIC_SEARCH_SCHEMA_VERSIONS:
        for node in nodes:
            expected_kind = "branch" if node["node_id"] in parent_ids else "leaf"
            if node.get("row_kind") != expected_kind:
                raise ValueError("row_kind does not match the document tree")
            expected_embedding_text = _canonical_embedding_text(
                node.get("title_path"),
                node.get("title"),
                node.get("summary") if expected_kind == "branch" else node["leaf_text"],
            )
            if node.get("embedding_text") != expected_embedding_text:
                raise ValueError("embedding_text is not canonical")
            _validate_hash(node.get("embedding_text_hash"), "embedding_text_hash")
            if node["embedding_text_hash"] != _sha256_text(expected_embedding_text):
                raise ValueError("embedding_text_hash mismatch")

    if schema_version == SEARCH_SCHEMA_VERSION:
        revision_payload = {
            "revision_recipe": sidecar["revision_recipe"],
            "source_content_hash": sidecar["source_content_hash"],
            "document": document,
            "nodes": nodes_without_hashes,
        }
    else:
        revision_payload = {"document": document, "nodes": nodes_without_hashes}
    if sidecar["document_revision"] != _canonical_hash(revision_payload):
        raise ValueError("document_revision mismatch")

    sidecar_without_hash = {
        key: value for key, value in sidecar.items() if key != "content_hash"
    }
    if sidecar["content_hash"] != _canonical_hash(sidecar_without_hash):
        raise ValueError("sidecar content_hash mismatch")


def search_sidecar_path(workspace: Path, doc_id: str) -> Path:
    _validate_doc_id(doc_id)
    return Path(workspace) / "_search" / "evidence" / f"{doc_id}.json"


def read_search_sidecar(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        sidecar = json.loads(path.read_text(encoding="utf-8"))
        validate_search_sidecar(sidecar)
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None
    return sidecar


def write_search_sidecar(path: Path, sidecar: dict) -> None:
    validate_search_sidecar(sidecar)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    operation_failed = False
    try:
        temporary.write_text(
            json.dumps(sidecar, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except BaseException:
        operation_failed = True
        raise
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            if not operation_failed:
                raise

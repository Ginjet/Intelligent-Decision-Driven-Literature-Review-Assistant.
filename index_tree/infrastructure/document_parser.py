"""Synchronous adapter over the PDF and Markdown parser implementations."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pageindex_environment import environment_scope

from ..config import BackendSettings, load_settings
from ..domain.models import ParsedDocument, UploadedDocument
from .assets import create_asset_staging
from .parsing import markdown_tree, pdf_tree
from .parsing.parse_checkpoint import ParseCheckpoint
from .search.sidecar import build_search_sidecar


_PDF_SUFFIXES = frozenset({".pdf"})
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
_UNBOUND_DOC_ID = "parsed-document"


def _run_coroutine(coroutine):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def _run_blocking(callable_):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return callable_()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(callable_).result()


def _source_hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _document_type(filename: str) -> str:
    suffix = Path(filename).suffix.casefold()
    if suffix in _PDF_SUFFIXES:
        return "pdf"
    if suffix in _MARKDOWN_SUFFIXES:
        return "md"
    raise ValueError("uploaded document must have a PDF or Markdown extension")


def _uploaded_name(filename: str) -> str:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        raise ValueError("uploaded document filename must include a file name")
    return name


def _clean_visual_index(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        entry.pop("source_pdf", None)
        cleaned.append(entry)
    return cleaned


class BackendDocumentParser:
    """Parse an upload without exposing parser-owned temporary paths."""

    def __init__(
        self,
        settings: BackendSettings | Mapping[str, Any] | None = None,
        *,
        environment: Mapping[str, str] | None = None,
        checkpoint_root: str | Path | None = None,
    ) -> None:
        self.environment = None if environment is None else dict(environment)
        self.settings = (
            load_settings(settings)
            if self.environment is None
            else load_settings(settings, environ=self.environment)
        )
        if isinstance(checkpoint_root, str) and not checkpoint_root.strip():
            raise ValueError("checkpoint_root must be a non-empty path")
        if checkpoint_root is not None and not isinstance(
            checkpoint_root, (str, Path)
        ):
            raise TypeError("checkpoint_root must be a string or Path")
        self.checkpoint_root = (
            Path(checkpoint_root).expanduser().resolve(strict=False)
            if checkpoint_root is not None
            else None
        )

    def parse(
        self,
        upload: UploadedDocument,
        *,
        doc_id: str | None = None,
        assets_root: str | Path | None = None,
    ) -> ParsedDocument:
        if self.environment is None:
            return self._parse(upload, doc_id=doc_id, assets_root=assets_root)
        with environment_scope(self.environment):
            return self._parse(upload, doc_id=doc_id, assets_root=assets_root)

    def _parse(
        self,
        upload: UploadedDocument,
        *,
        doc_id: str | None = None,
        assets_root: str | Path | None = None,
    ) -> ParsedDocument:
        if not isinstance(upload, UploadedDocument):
            raise TypeError("upload must be an UploadedDocument")
        document_type = _document_type(upload.filename)
        resolved_doc_id = doc_id or _UNBOUND_DOC_ID
        source_hash = _source_hash(upload.content)
        doc_name = _uploaded_name(upload.filename)
        enrichment_enabled = bool(self.settings.model.strip())

        with tempfile.TemporaryDirectory(prefix="pageindex-parse-") as temp_dir:
            suffix = ".pdf" if document_type == "pdf" else ".md"
            source_path = Path(temp_dir) / f"source{suffix}"
            upload_started = time.perf_counter()
            source_path.write_bytes(upload.content)
            upload_write_ms = (time.perf_counter() - upload_started) * 1000
            if document_type == "pdf":
                asset_destination = None
                if assets_root is not None:
                    asset_destination = create_asset_staging(assets_root)
                result = _run_blocking(
                    lambda: pdf_tree.page_index(
                        str(source_path),
                        model=self.settings.model,
                        toc_check_page_num=self.settings.toc_check_page_num,
                        max_page_num_each_node=self.settings.max_page_num_each_node,
                        max_token_num_each_node=self.settings.max_token_num_each_node,
                        if_add_node_id="yes",
                        if_add_node_summary="yes" if enrichment_enabled else "no",
                        if_add_doc_description="yes" if enrichment_enabled else "no",
                        if_add_node_text="yes",
                        pdf_parser=self.settings.pdf_parser,
                        mineru_backend=self.settings.mineru_backend,
                        mineru_fallback_backend=self.settings.mineru_fallback_backend,
                        fallback_parser=self.settings.fallback_parser,
                        mineru_hybrid_batch_ratio=self.settings.mineru_hybrid_batch_ratio,
                        mineru_tree_builder=self.settings.mineru_tree_builder,
                        return_page_content=True,
                        parsed_asset_staging=asset_destination,
                        source_hash=source_hash,
                        checkpoint_root=self.checkpoint_root,
                        upload_write_ms=upload_write_ms,
                    )
                )
                pages = result.get("pages") or []
                document = {
                    "id": resolved_doc_id,
                    "type": "pdf",
                    "doc_name": doc_name,
                    "doc_description": result.get("doc_description", ""),
                    "page_count": len(pages),
                    "structure": result["structure"],
                    "pages": pages,
                    "parser_info": result.get("parser_info", {}),
                    "visual_index": _clean_visual_index(
                        result.get("visual_index", [])
                    ),
                    "parsed_blocks": result.get("parsed_blocks", []),
                    "parsed_assets": result.get("parsed_assets", []),
                }
                parser_info = document["parser_info"]
                if parser_info.get("tree_builder") in {
                    "mineru_flash_hierarchy",
                    "pageindex_flash",
                }:
                    document["doc_title"] = parser_info.get("doc_title", "")
                    document["tree_diagnostics"] = {
                        key: value
                        for key, value in parser_info.items()
                        if key
                        not in {
                            "parser",
                            "parser_backend",
                            "fallback_chain",
                            "fallback_reason",
                            "doc_title",
                        }
                    }
            else:
                result = _run_coroutine(
                    markdown_tree.md_to_tree(
                        md_path=str(source_path),
                        if_thinning=False,
                        if_add_node_summary="yes" if enrichment_enabled else "no",
                        summary_token_threshold=200,
                        model=self.settings.model,
                        if_add_doc_description="yes" if enrichment_enabled else "no",
                        if_add_node_text="yes",
                        if_add_node_id="yes",
                    )
                )
                document = {
                    "id": resolved_doc_id,
                    "type": "md",
                    "doc_name": doc_name,
                    "doc_description": result.get("doc_description", ""),
                    "line_count": result.get("line_count", 0),
                    "structure": result["structure"],
                }

        document["source_content_hash"] = source_hash
        sidecar = build_search_sidecar(
            resolved_doc_id,
            document,
            source_hash=source_hash,
        )
        revision = sidecar["document_revision"]
        document["document_revision"] = revision
        return ParsedDocument(
            document_type=document_type,
            doc_name=doc_name,
            document=document,
            sidecar=sidecar,
            document_revision=revision,
        )

    def clear_checkpoint(self, upload: UploadedDocument) -> None:
        """Clear a consumed MinerU checkpoint after the document is published."""

        if not isinstance(upload, UploadedDocument):
            raise TypeError("upload must be an UploadedDocument")
        if (
            self.checkpoint_root is None
            or _document_type(upload.filename) != "pdf"
            or self.settings.pdf_parser != "mineru"
            or self.settings.mineru_tree_builder != "flash"
        ):
            return
        ParseCheckpoint(self.checkpoint_root, _source_hash(upload.content)).clear()


__all__ = ["BackendDocumentParser"]

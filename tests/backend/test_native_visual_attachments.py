from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from index_tree.api.app import create_app
from index_tree.config import BackendSettings
from index_tree.flash.api import page_index_flash
from index_tree.infrastructure import document_parser as parser_module
from index_tree.infrastructure.parsing import pdf_backend, pdf_tree
from index_tree.infrastructure.parsing.pdf_backend import (
    _normalize_native_bbox,
    parse_native_pdf_pages,
    parse_pdf_pages,
)
from index_tree.infrastructure.parsing.visuals import (
    attach_visual_evidence,
    enrich_tree_with_visual_evidence,
)
from index_tree.runtime import Runtime


_TEST_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _pdf_bytes(
    *,
    duplicate_image: bool = False,
    include_caption: bool = True,
    include_second_page_image: bool = False,
) -> bytes:
    document = pymupdf.open()
    try:
        page = document.new_page(width=300, height=240)
        image_bbox = pymupdf.Rect(60, 60, 180, 140)
        page.insert_image(image_bbox, stream=_TEST_PNG)
        if duplicate_image:
            page.insert_image(image_bbox, stream=_TEST_PNG)
        if include_caption:
            page.insert_text((60, 165), "Figure 1. Native fixture")

        second_page = document.new_page(width=300, height=240)
        if include_second_page_image:
            second_page.insert_image(image_bbox, stream=_TEST_PNG)
            second_page.insert_text((60, 165), "Figure 2. Unowned fixture")
        second_page.insert_text((60, 80), "This page has no embedded image.")
        return document.tobytes()
    finally:
        document.close()


def _native_result(
    data: bytes,
    *,
    asset_staging: Path | None = None,
):
    return parse_native_pdf_pages(
        io.BytesIO(data),
        model=None,
        asset_staging=asset_staging,
    )


def _native_http_tree(source_path: str | Path, **kwargs: object) -> dict[str, object]:
    parsed = parse_native_pdf_pages(
        source_path,
        model=None,
        asset_staging=kwargs.get("parsed_asset_staging"),
    )
    structure = [
        {
            "title": "Native root",
            "node_id": "0001",
            "start_index": 1,
            "end_index": 1,
        }
    ]
    structure = enrich_tree_with_visual_evidence(
        structure,
        parsed.visual_index,
        page_count=len(parsed.pages),
    )
    return {
        "doc_name": "native-fixture.pdf",
        "doc_description": "Native visual fixture",
        "structure": structure,
        "pages": parsed.pages,
        "parser_info": {
            "parser": "native",
            "parser_backend": "native",
            "fallback_chain": ["native"],
            "tree_builder": "pageindex_flash",
        },
        "visual_index": parsed.visual_index,
        "parsed_blocks": parsed.parsed_blocks,
        "parsed_assets": parsed.parsed_assets,
    }


def test_native_visual_records_deduplicate_caption_and_stage_png(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "assets"
    result = _native_result(
        _pdf_bytes(duplicate_image=True),
        asset_staging=staging,
    )

    assert len(result.visual_index) == 1
    visual = result.visual_index[0]
    assert visual["visual_id"] == "v0001"
    assert visual["type"] == "image"
    assert visual["page"] == 1
    assert visual["page_idx"] == 0
    assert visual["bbox"] == [60.0, 60.0, 180.0, 140.0]
    assert visual["caption"] == "Figure 1. Native fixture"
    assert visual["source_backend"] == "native"
    assert visual["needs_vlm"] is True
    assert visual["warnings"] == []

    asset = result.parsed_assets[0]
    assert asset["asset_id"] == visual["asset_id"]
    assert asset["available"] is True
    assert asset["media_type"] == "image/png"
    asset_path = staging / asset["relative_path"]
    assert asset_path.is_file()
    assert asset_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["assets"] == [asset]
    image_blocks = [
        block
        for block in result.parsed_blocks
        if block["content_type"] == "image"
    ]
    assert image_blocks == [
        {
            "page": 1,
            "block_id": "p0001-b0002",
            "content_type": "image",
            "text": "Figure 1. Native fixture",
            "bbox": [60.0, 60.0, 180.0, 140.0],
            "asset_id": visual["asset_id"],
        }
    ]
    assert result.parser_info["native_visual_extracted_count"] == 2
    assert result.parser_info["native_visual_deduplicated_count"] == 1
    assert result.parser_info["native_asset_available_count"] == 1
    assert result.parser_info["native_asset_unavailable_count"] == 0
    assert result.parser_info["native_visual_extraction_ms"] >= 0


def test_native_page_number_and_no_image_page_are_preserved() -> None:
    result = _native_result(_pdf_bytes(include_caption=False))

    assert len(result.pages) == 2
    assert result.pages[0]["page"] == 1
    assert result.pages[1]["page"] == 2
    assert result.visual_index[0]["page"] == 1
    assert [block for block in result.parsed_blocks if block["page"] == 2] == [
        {
            "page": 2,
            "block_id": "p0002-b0001",
            "content_type": "text",
            "text": "This page has no embedded image.",
        }
    ]


def test_native_visual_attachment_uses_one_based_inclusive_page_ranges() -> None:
    asset_ids = {
        f"asset-{letter * 64}" for letter in "abcde"
    }
    structure = [
        {
            "node_id": "root",
            "title": "Root",
            "start_index": 1,
            "end_index": 4,
            "nodes": [
                {
                    "node_id": "child",
                    "title": "Child",
                    "start_index": 2,
                    "end_index": 3,
                }
            ],
        }
    ]
    visuals = [
        {
            "visual_id": "v-root-start",
            "type": "image",
            "page": 1,
            "page_idx": 0,
            "caption": "root start",
            "bbox": [1, 1, 2, 2],
            "asset_id": asset_ids.pop(),
            "source_pdf": "private.pdf",
            "img_path": "private.png",
        },
        {
            "visual_id": "v-child-start",
            "type": "image",
            "page": 2,
            "page_idx": 1,
            "caption": "child start",
            "bbox": [1, 1, 2, 2],
            "asset_id": asset_ids.pop(),
            "warnings": ["internal"],
        },
        {
            "visual_id": "v-child-end",
            "type": "image",
            "page": 3,
            "page_idx": 2,
            "caption": "child end",
            "bbox": [1, 1, 2, 2],
            "asset_id": asset_ids.pop(),
        },
        {
            "visual_id": "v-root-end",
            "type": "image",
            "page": 4,
            "page_idx": 3,
            "caption": "root end",
            "bbox": [1, 1, 2, 2],
            "asset_id": asset_ids.pop(),
        },
        {
            "visual_id": "v-unowned",
            "type": "image",
            "page": 5,
            "page_idx": 4,
            "caption": "outside tree",
            "bbox": [1, 1, 2, 2],
            "asset_id": asset_ids.pop(),
        },
    ]

    result = enrich_tree_with_visual_evidence(
        structure,
        visuals,
        page_count=5,
    )

    assert [item["visual_id"] for item in result[0]["visual_refs"]] == [
        "v-root-start",
        "v-root-end",
    ]
    assert [item["visual_id"] for item in result[0]["nodes"][0]["visual_refs"]] == [
        "v-child-start",
        "v-child-end",
    ]
    assert all(
        set(item) == {"visual_id", "type", "page", "caption", "bbox", "asset_id"}
        for node in (result[0], result[0]["nodes"][0])
        for item in node["visual_refs"]
    )
    assert all(
        "page_idx" not in item
        and "source_pdf" not in item
        and "img_path" not in item
        and "warnings" not in item
        for node in (result[0], result[0]["nodes"][0])
        for item in node["visual_refs"]
    )


def test_nested_page_fallback_selects_deepest_node_and_deduplicates_ids() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 3,
            "nodes": [
                {
                    "node_id": "child",
                    "start_index": 2,
                    "end_index": 3,
                    "nodes": [
                        {
                            "node_id": "grandchild",
                            "start_index": 3,
                            "end_index": 3,
                        }
                    ],
                }
            ],
        }
    ]
    visuals = [
        {
            "visual_id": "v-deep",
            "type": "image",
            "page": 3,
            "page_idx": 2,
            "caption": "deep",
            "bbox": [1, 1, 2, 2],
        },
        {
            "visual_id": "v-deep",
            "type": "image",
            "page": 3,
            "page_idx": 2,
            "caption": "duplicate",
            "bbox": [1, 1, 2, 2],
        },
    ]

    result = enrich_tree_with_visual_evidence(structure, visuals, page_count=3)

    grandchild = result[0]["nodes"][0]["nodes"][0]
    assert [item["visual_id"] for item in grandchild["visual_refs"]] == ["v-deep"]
    assert "visual_refs" not in result[0]
    assert "visual_refs" not in result[0]["nodes"][0]


def test_native_global_visual_asset_and_block_records_stay_consistent_for_unowned_page(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "assets"
    result = _native_result(
        _pdf_bytes(include_second_page_image=True),
        asset_staging=staging,
    )
    visual_ids = {visual["visual_id"] for visual in result.visual_index}
    asset_ids = {asset["asset_id"] for asset in result.parsed_assets}
    image_blocks = [
        block for block in result.parsed_blocks if block["content_type"] == "image"
    ]

    assert {visual["page"] for visual in result.visual_index} == {1, 2}
    assert len(visual_ids) == len(result.visual_index) == 2
    assert asset_ids == {visual["asset_id"] for visual in result.visual_index}
    assert len(image_blocks) == len(visual_ids)
    assert {block["asset_id"] for block in image_blocks} == asset_ids
    assert {block["page"] for block in image_blocks} == {1, 2}
    manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
    assert {asset["asset_id"] for asset in manifest["assets"]} == asset_ids
    assert all(
        (staging / asset["relative_path"]).is_file()
        for asset in result.parsed_assets
    )

    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 1,
        }
    ]
    attached = enrich_tree_with_visual_evidence(
        structure,
        result.visual_index,
        page_count=2,
    )
    assert [item["page"] for item in attached[0]["visual_refs"]] == [1]


def test_mineru_direct_visual_owner_precedes_page_fallback() -> None:
    structure = [
        {
            "node_id": "root",
            "start_index": 1,
            "end_index": 3,
            "nodes": [
                {
                    "node_id": "child",
                    "start_index": 2,
                    "end_index": 3,
                }
            ],
        }
    ]
    visual_index = [
        {
            "visual_id": "v-direct",
            "type": "image",
            "page": 2,
            "asset_id": "asset-" + "a" * 64,
            "caption": "direct",
            "bbox": [1, 1, 2, 2],
        },
        {
            "visual_id": "v-fallback",
            "type": "image",
            "page": 2,
            "asset_id": "asset-" + "b" * 64,
            "caption": "fallback",
            "bbox": [1, 1, 2, 2],
        },
    ]

    result = attach_visual_evidence(
        structure,
        visual_index,
        page_count=3,
        owner_node_ids={"v-direct": "root"},
    )

    assert [item["visual_id"] for item in result.structure[0]["visual_refs"]] == [
        "v-direct"
    ]
    assert [
        item["visual_id"] for item in result.structure[0]["nodes"][0]["visual_refs"]
    ] == ["v-fallback"]
    assert result.diagnostics == {
        "direct_visual_ref_count": 1,
        "page_fallback_visual_ref_count": 1,
        "unattached_visual_ref_count": 0,
    }


def test_native_bbox_validation_rejects_invalid_display_coordinates() -> None:
    page_rect = pymupdf.Rect(0, 0, 300, 240)

    assert _normalize_native_bbox((60, 60, 180, 140), page_rect) == [
        60.0,
        60.0,
        180.0,
        140.0,
    ]
    assert _normalize_native_bbox([60, 60, 180], page_rect) is None
    assert _normalize_native_bbox([60, 60, 180, "140"], page_rect) is None
    assert _normalize_native_bbox([180, 60, 60, 140], page_rect) is None
    assert _normalize_native_bbox([-1, 60, 180, 140], page_rect) is None
    assert _normalize_native_bbox([60, 60, 301, 140], page_rect) is None


def test_native_without_staging_returns_unavailable_metadata() -> None:
    result = _native_result(_pdf_bytes())

    visual = result.visual_index[0]
    asset = result.parsed_assets[0]
    assert asset["asset_id"] == visual["asset_id"]
    assert asset["available"] is False
    assert asset["error"] == "asset_staging_not_configured"
    assert asset["relative_path"] is None
    assert visual["warnings"] == ["asset_staging_not_configured"]
    assert result.parser_info["native_asset_available_count"] == 0
    assert result.parser_info["native_asset_unavailable_count"] == 1


def test_native_asset_id_is_stable_across_staging_roots(tmp_path: Path) -> None:
    first = _native_result(_pdf_bytes(), asset_staging=tmp_path / "first")
    second = _native_result(_pdf_bytes(), asset_staging=tmp_path / "second")

    assert first.visual_index[0]["asset_id"] == second.visual_index[0]["asset_id"]
    assert first.parsed_assets[0]["relative_path"] == second.parsed_assets[0][
        "relative_path"
    ]


def test_native_crop_failure_preserves_locator_and_publishes_no_png(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staging = tmp_path / "assets"

    def fail_crop(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("crop failed")

    monkeypatch.setattr(pdf_backend, "_render_native_crop", fail_crop)
    result = _native_result(_pdf_bytes(), asset_staging=staging)

    assert result.visual_index[0]["bbox"] == [60.0, 60.0, 180.0, 140.0]
    assert result.visual_index[0]["asset_id"] == result.parsed_assets[0]["asset_id"]
    assert result.parsed_assets[0]["available"] is False
    assert result.parsed_assets[0]["error"] == "native_asset_staging_failed"
    assert result.parser_info["native_asset_unavailable_count"] == 1
    assert not list((staging / "assets").glob("*.png"))


def test_native_extraction_failure_does_not_publish_partial_assets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staging = tmp_path / "assets"
    staging.mkdir()
    sentinel = staging / "keep.txt"
    sentinel.write_text("existing", encoding="utf-8")

    def fail_open(_doc: object):
        raise RuntimeError("cannot inspect PDF")

    monkeypatch.setattr(pdf_backend, "_open_native_pdf", fail_open)
    with pytest.raises(RuntimeError, match="cannot inspect PDF"):
        _native_result(_pdf_bytes(), asset_staging=staging)

    assert sentinel.read_text(encoding="utf-8") == "existing"
    assert not (staging / "manifest.json").exists()


def test_parse_pdf_pages_passes_native_asset_staging(tmp_path: Path) -> None:
    staging = tmp_path / "assets"
    result = parse_pdf_pages(
        io.BytesIO(_pdf_bytes()),
        model=None,
        pdf_parser="native",
        parsed_asset_staging=staging,
    )

    assert result.parsed_assets[0]["available"] is True
    assert (staging / result.parsed_assets[0]["relative_path"]).is_file()


def test_native_flash_tree_attaches_visual_locator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "native-fixture.pdf"
    source.write_bytes(_pdf_bytes())

    def deterministic_flash(_doc: object) -> dict[str, object]:
        return {
            "doc_title": "Native fixture",
            "structure": [
                {
                    "title": "Native root",
                    "node_id": "0001",
                    "start_index": 1,
                    "end_index": 2,
                    "nodes": [],
                }
            ],
        }

    monkeypatch.setattr(pdf_tree, "page_index_flash", deterministic_flash)
    result = pdf_tree.page_index(
        str(source),
        model="",
        pdf_parser="native",
        if_add_node_id="yes",
        if_add_node_summary="no",
        if_add_doc_description="no",
        if_add_node_text="no",
        return_page_content=True,
        parsed_asset_staging=tmp_path / "assets",
    )

    node = result["structure"][0]
    assert node["visual_refs"] == [
        {
            "visual_id": "v0001",
            "type": "image",
            "page": 1,
            "caption": "Figure 1. Native fixture",
            "bbox": [60.0, 60.0, 180.0, 140.0],
            "asset_id": result["visual_index"][0]["asset_id"],
        }
    ]
    assert node["visual_ref_count"] == 1
    assert node["visual_pages"] == [1]
    assert result["parser_info"]["unique_page_fallback_visual_ref_count"] == 1
    removed_parser_key = "flash_" + "heading_" + "anchor_count"
    assert removed_parser_key not in result["parser_info"]


def test_page_index_flash_public_shape_has_no_owner_metadata() -> None:
    result = page_index_flash(io.BytesIO(_pdf_bytes()))

    assert set(result) == {"doc_name", "doc_title", "structure"}


def test_native_flash_tree_uses_common_ancestor_without_heading_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "native-common-ancestor.pdf"
    source.write_bytes(_pdf_bytes())

    def deterministic_flash(_doc: object) -> dict[str, object]:
        return {
            "doc_title": "Native fixture",
            "structure": [
                {
                    "title": "Native root",
                    "node_id": "root",
                    "start_index": 1,
                    "end_index": 2,
                    "nodes": [
                        {"title": "Left", "node_id": "left", "start_index": 1, "end_index": 2},
                        {"title": "Right", "node_id": "right", "start_index": 1, "end_index": 2},
                    ],
                }
            ],
        }

    monkeypatch.setattr(pdf_tree, "page_index_flash", deterministic_flash)
    result = pdf_tree.page_index(
        str(source),
        model="",
        pdf_parser="native",
        if_add_node_id="yes",
        if_add_node_summary="no",
        if_add_doc_description="no",
        if_add_node_text="no",
        return_page_content=True,
        parsed_asset_staging=tmp_path / "assets",
    )

    root = result["structure"][0]
    assert [ref["visual_id"] for ref in root["visual_refs"]] == ["v0001"]
    assert all("visual_refs" not in child for child in root["nodes"])
    assert result["parser_info"]["common_ancestor_visual_ref_count"] == 1
    assert result["parser_info"]["ambiguous_page_visual_ref_count"] == 1
    removed_diagnostic_key = "heading_" + "anchor_visual_ref_count"
    assert removed_diagnostic_key not in result["parser_info"]


def test_native_flash_tree_retains_visual_when_roots_have_no_common_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "native-document-level.pdf"
    source.write_bytes(_pdf_bytes())

    def deterministic_flash(_doc: object) -> dict[str, object]:
        return {
            "doc_title": "Native fixture",
            "structure": [
                {"title": "Left root", "node_id": "left", "start_index": 1, "end_index": 2},
                {"title": "Right root", "node_id": "right", "start_index": 1, "end_index": 2},
            ],
        }

    monkeypatch.setattr(pdf_tree, "page_index_flash", deterministic_flash)
    result = pdf_tree.page_index(
        str(source),
        model="",
        pdf_parser="native",
        if_add_node_id="yes",
        if_add_node_summary="no",
        if_add_doc_description="no",
        if_add_node_text="no",
        return_page_content=True,
        parsed_asset_staging=tmp_path / "assets",
    )

    assert all("visual_refs" not in node for node in result["structure"])
    assert len(result["visual_index"]) == 1
    assert len(result["parsed_assets"]) == 1
    assert any(block["content_type"] == "image" for block in result["parsed_blocks"])
    assert result["parser_info"]["unattached_visual_ref_count"] == 1
    assert result["parser_info"]["ambiguous_page_visual_ref_count"] == 1


def test_native_evidence_pages_and_assets_share_existing_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deterministic_page_index(source_path: str | Path, **kwargs: object):
        parsed = parse_native_pdf_pages(
            source_path,
            model=None,
            asset_staging=kwargs.get("parsed_asset_staging"),
        )
        structure = [
            {
                "title": "Native root",
                "node_id": "0001",
                "start_index": 1,
                "end_index": len(parsed.pages),
                "nodes": [],
            }
        ]
        structure = enrich_tree_with_visual_evidence(
            structure,
            parsed.visual_index,
            page_count=len(parsed.pages),
        )
        return {
            "doc_name": "native-fixture.pdf",
            "doc_description": "Native visual fixture",
            "structure": structure,
            "pages": parsed.pages,
            "parser_info": {
                "parser": "native",
                "parser_backend": "native",
                "fallback_chain": ["native"],
                "tree_builder": "pageindex_flash",
            },
            "visual_index": parsed.visual_index,
            "parsed_blocks": parsed.parsed_blocks,
            "parsed_assets": parsed.parsed_assets,
        }

    monkeypatch.setattr(parser_module.pdf_tree, "page_index", deterministic_page_index)
    settings = BackendSettings(
        model="",
        embedding_provider="none",
        reranker_provider="none",
        reranker_required=False,
    )
    runtime = Runtime(tmp_path / "runtime", settings=settings)
    try:
        with TestClient(create_app(runtime)) as http:
            uploaded = http.post(
                "/documents",
                files={
                    "file": (
                        "native-fixture.pdf",
                        _pdf_bytes(),
                        "application/pdf",
                    )
                },
                data={"mode": "auto"},
            )
            assert uploaded.status_code == 201, uploaded.text
            mutation = uploaded.json()
            document_ref = {
                "doc_id": mutation["doc_id"],
                "document_revision": mutation["document_revision"],
            }

            source = http.get(
                f"/agent/documents/{document_ref['doc_id']}/source",
                params={"document_revision": document_ref["document_revision"]},
            )
            assert source.status_code == 200, source.text
            assert source.headers["content-type"].startswith("application/pdf")
            assert source.content.startswith(b"%PDF")

            stale_source = http.get(
                f"/agent/documents/{document_ref['doc_id']}/source",
                params={"document_revision": "sha256:" + "0" * 64},
            )
            assert stale_source.status_code == 409, stale_source.text
            assert stale_source.json()["error"]["code"] == "stale_revision"

            node_ref = {**document_ref, "node_id": "0001"}

            refs = http.post("/agent/evidence/refs", json={"node_refs": [node_ref]})
            assert refs.status_code == 200, refs.text
            evidence_refs = refs.json()["results"][0]["value"]
            assert [item["physical_page"] for item in evidence_refs["page_refs"]] == [
                1,
                2,
            ]
            asset_refs = evidence_refs["extracted_asset_refs"]
            assert len(asset_refs) == 1

            pages = http.post(
                "/agent/evidence/pages",
                json={
                    "page_refs": [{**document_ref, "physical_page": 1}],
                    "include": ["text", "blocks", "assets"],
                },
            )
            assert pages.status_code == 200, pages.text
            page_value = pages.json()["results"][0]["value"]
            image_block = next(
                block
                for block in page_value["blocks"]
                if block["content_type"] == "image"
            )
            assert image_block["text"] == "Figure 1. Native fixture"
            assert image_block["bbox"] == [60.0, 60.0, 180.0, 140.0]
            assert image_block["asset_id"] == asset_refs[0]["asset_id"]
            assert page_value["asset_refs"] == asset_refs

            assets = http.post(
                "/agent/evidence/assets",
                json={"asset_refs": asset_refs},
            )
            assert assets.status_code == 200, assets.text
            asset_value = assets.json()["results"][0]["value"]
            assert asset_value["media_type"] == "image/png"
            assert base64.b64decode(asset_value["data_base64"]).startswith(
                b"\x89PNG\r\n\x1a\n"
            )
            assert "source_path" not in asset_value["metadata"]
            assert "img_path" not in asset_value["metadata"]

            stale_page = http.post(
                "/agent/evidence/pages",
                json={
                    "page_refs": [
                        {
                            **document_ref,
                            "document_revision": "sha256:" + "0" * 64,
                            "physical_page": 1,
                        }
                    ],
                    "include": ["text"],
                },
            )
            assert stale_page.status_code == 200, stale_page.text
            assert (
                stale_page.json()["results"][0]["error"]["code"]
                == "stale_revision"
            )

            unknown_asset = http.post(
                "/agent/evidence/assets",
                json={
                    "asset_refs": [
                        {
                            **document_ref,
                            "asset_id": "asset-" + "c" * 64,
                        }
                    ]
                },
            )
            assert unknown_asset.status_code == 200, unknown_asset.text
            assert (
                unknown_asset.json()["results"][0]["error"]["code"]
                == "asset_unavailable"
            )
    finally:
        runtime.close()


def test_native_http_evidence_keeps_unowned_visual_on_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parser_module.pdf_tree, "page_index", _native_http_tree)
    settings = BackendSettings(
        model="",
        embedding_provider="none",
        reranker_provider="none",
        reranker_required=False,
    )
    runtime = Runtime(tmp_path / "runtime", settings=settings)
    try:
        with TestClient(create_app(runtime)) as http:
            uploaded = http.post(
                "/documents",
                files={
                    "file": (
                        "native-fixture.pdf",
                        _pdf_bytes(include_second_page_image=True),
                        "application/pdf",
                    )
                },
                data={"mode": "auto"},
            )
            assert uploaded.status_code == 201, uploaded.text
            mutation = uploaded.json()
            document_ref = {
                "doc_id": mutation["doc_id"],
                "document_revision": mutation["document_revision"],
            }
            node_ref = {**document_ref, "node_id": "0001"}

            refs = http.post("/agent/evidence/refs", json={"node_refs": [node_ref]})
            assert refs.status_code == 200, refs.text
            node_value = refs.json()["results"][0]["value"]
            assert [item["physical_page"] for item in node_value["page_refs"]] == [1]
            assert len(node_value["extracted_asset_refs"]) == 1
            owner_asset_ref = node_value["extracted_asset_refs"][0]

            pages = http.post(
                "/agent/evidence/pages",
                json={
                    "page_refs": [{**document_ref, "physical_page": 2}],
                    "include": ["blocks", "assets"],
                },
            )
            assert pages.status_code == 200, pages.text
            page_value = pages.json()["results"][0]["value"]
            assert any(
                block["content_type"] == "image" for block in page_value["blocks"]
            )
            assert len(page_value["asset_refs"]) == 1
            unowned_asset_ref = page_value["asset_refs"][0]
            assert unowned_asset_ref != owner_asset_ref

            assets = http.post(
                "/agent/evidence/assets",
                json={"asset_refs": [unowned_asset_ref]},
            )
            assert assets.status_code == 200, assets.text
            asset_value = assets.json()["results"][0]["value"]
            assert asset_value["media_type"] == "image/png"
            assert base64.b64decode(asset_value["data_base64"]).startswith(
                b"\x89PNG\r\n\x1a\n"
            )
            assert "source_path" not in asset_value["metadata"]
            assert "img_path" not in asset_value["metadata"]
    finally:
        runtime.close()


def test_native_http_unavailable_asset_keeps_locator_and_stable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_crop(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("crop failed")

    monkeypatch.setattr(parser_module.pdf_tree, "page_index", _native_http_tree)
    monkeypatch.setattr(pdf_backend, "_render_native_crop", fail_crop)
    settings = BackendSettings(
        model="",
        embedding_provider="none",
        reranker_provider="none",
        reranker_required=False,
    )
    runtime = Runtime(tmp_path / "runtime", settings=settings)
    try:
        with TestClient(create_app(runtime)) as http:
            uploaded = http.post(
                "/documents",
                files={
                    "file": (
                        "native-fixture.pdf",
                        _pdf_bytes(include_second_page_image=True),
                        "application/pdf",
                    )
                },
                data={"mode": "auto"},
            )
            assert uploaded.status_code == 201, uploaded.text
            mutation = uploaded.json()
            document_ref = {
                "doc_id": mutation["doc_id"],
                "document_revision": mutation["document_revision"],
            }

            pages = http.post(
                "/agent/evidence/pages",
                json={
                    "page_refs": [{**document_ref, "physical_page": 2}],
                    "include": ["blocks", "assets"],
                },
            )
            assert pages.status_code == 200, pages.text
            page_value = pages.json()["results"][0]["value"]
            assert len(page_value["asset_refs"]) == 1
            asset_response = http.post(
                "/agent/evidence/assets",
                json={"asset_refs": page_value["asset_refs"]},
            )
            assert asset_response.status_code == 200, asset_response.text
            item = asset_response.json()["results"][0]
            assert item["error"]["code"] == "asset_unavailable"
    finally:
        runtime.close()

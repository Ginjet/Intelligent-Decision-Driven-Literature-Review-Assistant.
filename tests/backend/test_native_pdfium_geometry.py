from __future__ import annotations

import base64
import io
from pathlib import Path

import pymupdf
import pytest

from index_tree.pdfium_geometry import (
    PdfiumPageGeometry,
    canonical_bbox_from_pdfium,
    pdfium_bbox_from_canonical,
)
from index_tree.infrastructure.parsing.pdf_backend import (
    _pdfium_object_bbox,
    parse_native_pdf_pages,
)


class _Matrix:
    def __init__(self, a, b, c, d, e, f):
        self.a, self.b, self.c, self.d, self.e, self.f = a, b, c, d, e, f

    def multiply(self, other):
        return _Matrix(
            self.a * other.a + self.b * other.c,
            self.a * other.b + self.b * other.d,
            self.c * other.a + self.d * other.c,
            self.c * other.b + self.d * other.d,
            self.e * other.a + self.f * other.c + other.e,
            self.e * other.b + self.f * other.d + other.f,
        )

    def on_rect(self, left, bottom, right, top):
        points = (
            self.on_point(left, top),
            self.on_point(left, bottom),
            self.on_point(right, top),
            self.on_point(right, bottom),
        )
        return (
            min(point[0] for point in points),
            min(point[1] for point in points),
            max(point[0] for point in points),
            max(point[1] for point in points),
        )

    def on_point(self, x, y):
        return self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f


class _Object:
    def __init__(self, matrix, container=None):
        self._matrix = matrix
        self.container = container

    def get_matrix(self):
        return self._matrix


def test_pdfium_image_bbox_includes_form_object_transforms() -> None:
    image = _Object(_Matrix(49.85, 0, 0, -65.786, 760.86, 262.04))
    image.container = _Object(_Matrix(0.4682, 0, 0, 0.4682, 107.0168, 527.121))

    assert _pdfium_object_bbox(image) == pytest.approx(
        (463.251, 619.007, 486.591, 649.808),
        abs=0.001,
    )


@pytest.mark.parametrize(
    ("rotation", "expected"),
    [
        (0, [60.0, 60.0, 180.0, 140.0]),
        (90, [100.0, 60.0, 180.0, 180.0]),
        (180, [120.0, 100.0, 240.0, 180.0]),
        (270, [60.0, 120.0, 140.0, 240.0]),
    ],
)
def test_pdfium_bbox_normalization_handles_page_rotation(rotation, expected) -> None:
    geometry = PdfiumPageGeometry.from_view_box((0, 0, 300, 240), rotation)

    assert canonical_bbox_from_pdfium((60, 100, 180, 180), geometry) == expected
    assert pdfium_bbox_from_canonical(expected, geometry) == (60.0, 100.0, 180.0, 180.0)


def test_pdfium_bbox_normalization_uses_cropbox_origin() -> None:
    geometry = PdfiumPageGeometry.from_view_box((50, 40, 250, 200), 0)

    assert canonical_bbox_from_pdfium((60, 100, 180, 180), geometry) == [
        10.0,
        20.0,
        130.0,
        100.0,
    ]


@pytest.mark.parametrize(
    "bbox",
    [
        (60, 100, 60, 180),
        (60, 100, 180, 241),
        (float("nan"), 100, 180, 180),
        (60, 100, 301, 180),
    ],
)
def test_pdfium_bbox_normalization_rejects_invalid_or_out_of_page_values(bbox) -> None:
    geometry = PdfiumPageGeometry.from_view_box((0, 0, 300, 240), 0)

    assert canonical_bbox_from_pdfium(bbox, geometry) is None


_TEST_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_native_pdfium_rotation_keeps_visual_and_crop_available(tmp_path: Path) -> None:
    document = pymupdf.open()
    try:
        page = document.new_page(width=300, height=240)
        page.insert_image(pymupdf.Rect(60, 60, 100, 120), stream=_TEST_PNG)
        page.insert_text((60, 145), "Figure 1. Rotated fixture")
        page.set_rotation(90)
        source = io.BytesIO(document.tobytes())
    finally:
        document.close()

    result = parse_native_pdf_pages(source, model=None, asset_staging=tmp_path / "assets")

    assert result.visual_index[0]["page"] == 1
    assert result.visual_index[0]["bbox"] == [120.0, 60.0, 180.0, 100.0]
    assert result.visual_index[0]["caption"] == "Figure 1. Rotated fixture"
    assert result.parsed_assets[0]["available"] is True
    asset_path = tmp_path / "assets" / result.parsed_assets[0]["relative_path"]
    assert asset_path.is_file()
    assert asset_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

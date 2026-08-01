"""Shared PDFium page geometry and canonical bbox conversions."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable


class PdfiumGeometryError(ValueError):
    """Raised when a PDFium page geometry cannot be normalized."""


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _normalize_page_box(value: object) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise PdfiumGeometryError("page box must contain four numeric values")
    numbers = [_finite_number(item) for item in value]
    if any(item is None for item in numbers):
        raise PdfiumGeometryError("page box must contain finite numeric values")
    left, bottom, right, top = numbers  # type: ignore[misc]
    if right < left:
        left, right = right, left
    if top < bottom:
        bottom, top = top, bottom
    if right <= left or top <= bottom:
        raise PdfiumGeometryError("page box must have positive area")
    return left, bottom, right, top


def _normalize_rotation(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PdfiumGeometryError("page rotation must be an integer")
    rotation = value % 360
    if rotation not in {0, 90, 180, 270}:
        raise PdfiumGeometryError("page rotation must be 0, 90, 180, or 270")
    return rotation


@dataclass(frozen=True, slots=True)
class PdfiumPageGeometry:
    """The effective PDFium page box and displayed top-down dimensions."""

    page_box: tuple[float, float, float, float]
    rotation: int
    width: float
    height: float

    @classmethod
    def from_view_box(
        cls,
        page_box: Iterable[object],
        rotation: object = 0,
    ) -> "PdfiumPageGeometry":
        normalized_box = _normalize_page_box(tuple(page_box))
        normalized_rotation = _normalize_rotation(rotation)
        raw_width = normalized_box[2] - normalized_box[0]
        raw_height = normalized_box[3] - normalized_box[1]
        if normalized_rotation in {90, 270}:
            raw_width, raw_height = raw_height, raw_width
        return cls(
            page_box=normalized_box,
            rotation=normalized_rotation,
            width=raw_width,
            height=raw_height,
        )

    @classmethod
    def from_page(cls, page) -> "PdfiumPageGeometry":
        try:
            page_box = page.get_bbox()
        except Exception as _exc:  # noqa: BLE001 - normalize PDFium failures
            try:
                page_box = page.get_cropbox()
            except Exception as fallback_exc:  # noqa: BLE001
                raise PdfiumGeometryError("could not read PDFium page box") from fallback_exc
        try:
            rotation = page.get_rotation()
        except Exception as exc:  # noqa: BLE001 - invalid rotation is unavailable
            raise PdfiumGeometryError("could not read PDFium page rotation") from exc
        return cls.from_view_box(page_box, rotation)


def _user_to_display(point: tuple[float, float], geometry: PdfiumPageGeometry) -> tuple[float, float]:
    left, bottom, right, top = geometry.page_box
    raw_width = right - left
    raw_height = top - bottom
    x = point[0] - left
    y = point[1] - bottom
    if geometry.rotation == 0:
        return x, geometry.height - y
    if geometry.rotation == 90:
        return y, x
    if geometry.rotation == 180:
        return geometry.width - x, y
    return raw_height - y, raw_width - x


def _display_to_user(point: tuple[float, float], geometry: PdfiumPageGeometry) -> tuple[float, float]:
    left, bottom, right, top = geometry.page_box
    raw_width = right - left
    raw_height = top - bottom
    x, y = point
    if geometry.rotation == 0:
        user_x, user_y = x, geometry.height - y
    elif geometry.rotation == 90:
        user_x, user_y = y, x
    elif geometry.rotation == 180:
        user_x, user_y = geometry.width - x, y
    else:
        user_x, user_y = raw_width - y, raw_height - x
    return left + user_x, bottom + user_y


def _bbox_corners(bbox: tuple[float, float, float, float]):
    left, top, right, bottom = bbox
    return ((left, top), (right, top), (right, bottom), (left, bottom))


def canonical_bbox_from_pdfium(
    value: object,
    geometry: PdfiumPageGeometry,
    *,
    tolerance: float = 1e-4,
) -> list[float] | None:
    """Convert PDFium ``left,bottom,right,top`` to top-down canonical bbox."""

    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    numbers = [_finite_number(item) for item in value]
    if any(item is None for item in numbers):
        return None
    left, bottom, right, top = numbers  # type: ignore[misc]
    if right <= left or top <= bottom:
        return None
    page_left, page_bottom, page_right, page_top = geometry.page_box
    if (
        left < page_left - tolerance
        or bottom < page_bottom - tolerance
        or right > page_right + tolerance
        or top > page_top + tolerance
    ):
        return None
    points = [_user_to_display((x, y), geometry) for x, y in ((left, bottom), (right, top))]
    display_left = min(point[0] for point in points)
    display_right = max(point[0] for point in points)
    display_top = min(point[1] for point in points)
    display_bottom = max(point[1] for point in points)
    if (
        display_left < -tolerance
        or display_top < -tolerance
        or display_right > geometry.width + tolerance
        or display_bottom > geometry.height + tolerance
    ):
        return None
    display_left = min(max(display_left, 0.0), geometry.width)
    display_top = min(max(display_top, 0.0), geometry.height)
    display_right = min(max(display_right, 0.0), geometry.width)
    display_bottom = min(max(display_bottom, 0.0), geometry.height)
    if display_right <= display_left or display_bottom <= display_top:
        return None
    return [
        round(display_left, 3),
        round(display_top, 3),
        round(display_right, 3),
        round(display_bottom, 3),
    ]


def pdfium_bbox_from_canonical(
    value: object,
    geometry: PdfiumPageGeometry,
    *,
    tolerance: float = 1e-4,
) -> tuple[float, float, float, float] | None:
    """Convert canonical top-down bbox to PDFium page coordinates."""

    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    numbers = [_finite_number(item) for item in value]
    if any(item is None for item in numbers):
        return None
    left, top, right, bottom = numbers  # type: ignore[misc]
    if right <= left or bottom <= top:
        return None
    if (
        left < -tolerance
        or top < -tolerance
        or right > geometry.width + tolerance
        or bottom > geometry.height + tolerance
    ):
        return None
    points = [_display_to_user(point, geometry) for point in _bbox_corners((left, top, right, bottom))]
    user_left = min(point[0] for point in points)
    user_bottom = min(point[1] for point in points)
    user_right = max(point[0] for point in points)
    user_top = max(point[1] for point in points)
    return user_left, user_bottom, user_right, user_top


__all__ = [
    "PdfiumGeometryError",
    "PdfiumPageGeometry",
    "canonical_bbox_from_pdfium",
    "pdfium_bbox_from_canonical",
]

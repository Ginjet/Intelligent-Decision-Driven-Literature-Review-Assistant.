"""Safe, deterministic PDF page rendering helpers.

The evidence service consumes page images as bytes.  Keeping rendering in this
module lets the service avoid returning parser, workspace, or temporary output
paths to an Agent.  All rendered pages use the same PNG/200 DPI profile.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


IMAGE_DPI = 200
IMAGE_FORMAT = "png"
RENDER_PROFILE = f"{IMAGE_FORMAT}@{IMAGE_DPI}dpi"


class PageRenderError(Exception):
    """Raised when a PDF page cannot be rendered safely."""


def _is_link_like(path: Path) -> bool:
    """Treat symbolic links and Windows junctions as unsafe indirection."""

    try:
        return path.is_symlink() or (
            hasattr(path, "is_junction") and path.is_junction()
        )
    except OSError:
        return True


def _path_has_link(path: Path) -> bool:
    """Check every existing component without following a caller-controlled link."""

    current = path
    parts: list[Path] = []
    while current != current.parent:
        parts.append(current)
        current = current.parent
    parts.append(current)
    for component in reversed(parts):
        if component.exists() or _is_link_like(component):
            if _is_link_like(component):
                return True
    return False


def _load_pymupdf() -> Any:
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise PageRenderError(
                "PyMuPDF is required for rendered page evidence."
            ) from exc
    return pymupdf


def _coerce_page(value: object) -> int:
    if isinstance(value, bool):
        raise PageRenderError("page must be a positive integer")
    if isinstance(value, int):
        page = value
    elif isinstance(value, str) and value.isdigit():
        page = int(value)
    else:
        raise PageRenderError("page must be a positive integer")
    if page < 1:
        raise PageRenderError("page must be a positive integer")
    return page


def _coerce_dpi(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value != IMAGE_DPI:
        raise PageRenderError(f"dpi must be exactly {IMAGE_DPI}")
    return value


def _read_pdf_input(pdf: bytes | bytearray | memoryview | str | Path) -> tuple[bytes | None, Path | None]:
    if isinstance(pdf, (bytes, bytearray, memoryview)):
        data = bytes(pdf)
        if not data:
            raise PageRenderError("source PDF is empty")
        return data, None
    if not isinstance(pdf, (str, Path)):
        raise PageRenderError("source PDF is unavailable")
    source = Path(pdf).expanduser()
    if _path_has_link(source) or not source.is_file():
        raise PageRenderError("source PDF is unavailable")
    try:
        return source.read_bytes(), source
    except (OSError, ValueError) as exc:
        raise PageRenderError("source PDF is unavailable") from exc


def render_pdf_page_bytes(
    pdf: bytes | bytearray | memoryview | str | Path,
    page: int | str,
    *,
    dpi: int = IMAGE_DPI,
) -> dict[str, Any]:
    """Render one PDF page and return bytes plus deterministic metadata.

    A path is accepted for infrastructure callers, but it is never included in
    the returned mapping.  Callers that already hold source bytes can avoid all
    filesystem access by passing those bytes directly.
    """

    page_number = _coerce_page(page)
    _coerce_dpi(dpi)
    data, source = _read_pdf_input(pdf)
    pymupdf = _load_pymupdf()
    document = None
    try:
        if data is not None:
            document = pymupdf.open(stream=data, filetype="pdf")
        else:  # pragma: no cover - _read_pdf_input currently always returns bytes
            document = pymupdf.open(str(source))
        if page_number > len(document):
            raise PageRenderError("page is outside the PDF page range")
        pdf_page = document[page_number - 1]
        pixmap = pdf_page.get_pixmap(dpi=IMAGE_DPI)
        image_bytes = pixmap.tobytes(output=IMAGE_FORMAT)
    except PageRenderError:
        raise
    except Exception as exc:
        raise PageRenderError("failed to render PDF page") from exc
    finally:
        if document is not None:
            try:
                document.close()
            except Exception:
                pass
    return {
        "page": page_number,
        "format": IMAGE_FORMAT,
        "dpi": IMAGE_DPI,
        "render_profile": RENDER_PROFILE,
        "data": image_bytes,
        "cached": False,
    }

__all__ = [
    "IMAGE_DPI",
    "IMAGE_FORMAT",
    "RENDER_PROFILE",
    "PageRenderError",
    "render_pdf_page_bytes",
]

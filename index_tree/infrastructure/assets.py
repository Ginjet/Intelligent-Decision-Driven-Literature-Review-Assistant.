"""Helpers for staging and publishing parser-extracted assets.

The PDF parser runs MinerU in a temporary directory.  This module keeps the
temporary path private and gives callers a small, revision-friendly contract:
asset metadata contains a stable id and a workspace-relative path, while the
bytes are copied only when a caller explicitly provides a staging directory.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Iterable


ASSET_MANIFEST_NAME = "manifest.json"
_ASSET_ID_RE = re.compile(r"^asset-[0-9a-f]{64}$")
_RESERVED_METADATA_FIELDS = {
    "asset_id",
    "type",
    "content_type",
    "page",
    "bbox",
    "relative_path",
    "available",
    "media_type",
    "error",
    "source_path",
    "img_path",
}


def _is_link_like(path: Path) -> bool:
    """Treat symbolic links and Windows junctions as filesystem indirection."""

    try:
        return path.is_symlink() or (
            hasattr(path, "is_junction") and path.is_junction()
        )
    except OSError:
        return True


def create_asset_staging(path: str | Path) -> Path:
    """Create and return an asset staging directory."""

    staging = Path(path).expanduser()
    if _is_link_like(staging):
        raise ValueError("asset staging directory must not be a symbolic link")
    staging.mkdir(parents=True, exist_ok=True)
    if not staging.is_dir() or _is_link_like(staging):
        raise ValueError("asset staging path must be a directory")
    return staging


def stable_asset_id(
    source_ref: str | None,
    *,
    page: int,
    item_index: int,
    content_type: str,
    bbox: object = None,
) -> str:
    """Return a deterministic id independent of temporary filesystem paths."""

    payload = {
        "source_ref": str(source_ref or ""),
        "page": page,
        "item_index": item_index,
        "content_type": str(content_type or ""),
        "bbox": bbox,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"asset-{hashlib.sha256(encoded).hexdigest()}"


def _validate_asset_id(asset_id: str) -> str:
    if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
        raise ValueError("asset_id is invalid")
    return asset_id


def _safe_suffix(source_path: Path) -> str:
    suffix = source_path.suffix.lower()
    if not suffix or len(suffix) > 12 or not re.fullmatch(r"\.[a-z0-9]+", suffix):
        return ".bin"
    return suffix


def _relative_asset_path(asset_id: str, source_path: Path) -> str:
    _validate_asset_id(asset_id)
    # Keep Windows workspace paths comfortably below the legacy MAX_PATH
    # boundary. The manifest remains keyed by the full stable asset_id.
    digest = asset_id.removeprefix("asset-")
    return PurePosixPath(
        "assets", f"{digest[:32]}{_safe_suffix(source_path)}"
    ).as_posix()


def _validated_relative_asset_path(value: object) -> PurePosixPath:
    """Validate the single-directory asset layout used by this module.

    Backslashes are normalized for workspaces written by older Windows builds,
    while absolute paths, traversal, drive-qualified paths, and nested paths are
    rejected.
    """

    if not isinstance(value, str) or not value.strip():
        raise ValueError("asset relative_path is invalid")
    normalized = value.strip().replace("\\", "/")
    relative = PurePosixPath(normalized)
    if (
        relative.is_absolute()
        or len(relative.parts) != 2
        or relative.parts[0] != "assets"
        or relative.parts[1] in {"", ".", ".."}
        or ":" in relative.parts[1]
    ):
        raise ValueError("asset relative_path is invalid")
    return relative


def _under_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _path_has_symlink(root: Path, relative: PurePosixPath) -> bool:
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link_like(current):
            return True
    return False


def _normalize_manifest_assets(assets: Iterable[dict]) -> list[dict]:
    normalized = []
    seen_ids = set()
    for asset in assets:
        if not isinstance(asset, dict):
            raise ValueError("asset manifest entries must be objects")
        value = dict(asset)
        asset_id = _validate_asset_id(value.get("asset_id"))
        if asset_id in seen_ids:
            raise ValueError(f"duplicate asset_id in manifest: {asset_id}")
        seen_ids.add(asset_id)
        if not isinstance(value.get("available"), bool):
            raise ValueError("asset available must be a boolean")
        if value["available"]:
            value["relative_path"] = _validated_relative_asset_path(
                value.get("relative_path")
            ).as_posix()
        elif value.get("relative_path") is not None:
            raise ValueError("unavailable assets must not have a relative_path")
        value.pop("source_path", None)
        value.pop("img_path", None)
        normalized.append(value)
    return normalized


def _read_manifest_assets(root: Path, *, strict: bool) -> list[dict]:
    if _is_link_like(root):
        if strict:
            raise ValueError("asset root must not be a symbolic link")
        return []
    manifest_path = root / ASSET_MANIFEST_NAME
    if not manifest_path.is_file() or _is_link_like(manifest_path):
        if strict and manifest_path.exists():
            raise ValueError("asset manifest must be a regular file")
        return []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw_assets = manifest.get("assets", []) if isinstance(manifest, dict) else []
        if not isinstance(raw_assets, list):
            raise ValueError("asset manifest assets must be a list")
        return _normalize_manifest_assets(raw_assets)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        if strict:
            raise
        return []


def stage_asset(
    source_path: str | Path,
    staging_dir: str | Path,
    asset_id: str,
    *,
    content_type: str,
    page: int,
    bbox: object = None,
    metadata: dict | None = None,
) -> dict:
    """Copy one parser asset into staging and return safe metadata.

    ``source_path`` is resolved only for the copy operation.  The returned
    metadata never contains that path; consumers receive a path relative to
    the eventual published asset root.
    """

    _validate_asset_id(asset_id)
    source = Path(source_path).expanduser()
    staging = create_asset_staging(staging_dir).resolve()
    if not source.is_file():
        raise FileNotFoundError(str(source))

    relative_path = _relative_asset_path(asset_id, source)
    destination = (staging / relative_path).resolve()
    if not _under_root(destination, staging):
        raise ValueError("asset destination escapes staging directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)

    result = {
        "asset_id": asset_id,
        "type": str(content_type),
        "content_type": str(content_type),
        "page": int(page),
        "bbox": bbox,
        "relative_path": relative_path,
        "available": True,
        "media_type": mimetypes.guess_type(destination.name)[0]
        or "application/octet-stream",
    }
    if metadata:
        result.update(
            {
                key: value
                for key, value in metadata.items()
                if key not in _RESERVED_METADATA_FIELDS
            }
        )
    return result


def unavailable_asset_metadata(
    asset_id: str,
    *,
    content_type: str,
    page: int,
    bbox: object = None,
    reason: str = "asset_unavailable",
) -> dict:
    """Build metadata for an asset referenced by MinerU but not present."""

    _validate_asset_id(asset_id)
    return {
        "asset_id": asset_id,
        "type": str(content_type),
        "content_type": str(content_type),
        "page": int(page),
        "bbox": bbox,
        "relative_path": None,
        "available": False,
        "error": reason,
    }


def write_asset_manifest(staging_dir: str | Path, assets: Iterable[dict]) -> Path:
    """Write a deterministic manifest in a staging or published directory."""

    root = create_asset_staging(staging_dir)
    manifest = {
        "schema_version": 1,
        "assets": _normalize_manifest_assets(assets),
    }
    path = root / ASSET_MANIFEST_NAME
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def publish_asset_staging(
    staging_dir: str | Path,
    destination_dir: str | Path,
    *,
    assets: Iterable[dict] | None = None,
) -> Path:
    """Publish staged files into a destination directory and return its path."""

    staging_input = Path(staging_dir).expanduser()
    if _is_link_like(staging_input):
        raise ValueError("asset staging directory must not be a symbolic link")
    staging = staging_input.resolve()
    destination_input = Path(destination_dir).expanduser()
    if _is_link_like(destination_input):
        raise ValueError("asset destination directory must not be a symbolic link")
    if not staging.is_dir():
        raise FileNotFoundError(str(staging))

    if assets is None:
        assets = _read_manifest_assets(staging_input, strict=True)
    normalized_assets = _normalize_manifest_assets(assets)

    sources = []
    for asset in normalized_assets:
        if not asset["available"]:
            continue
        relative = _validated_relative_asset_path(asset["relative_path"])
        if _path_has_symlink(staging, relative):
            raise ValueError("asset staging contains a symbolic link")
        source = staging.joinpath(*relative.parts).resolve()
        if not _under_root(source, staging) or not source.is_file():
            raise FileNotFoundError(str(source))
        sources.append((relative, source))

    destination = create_asset_staging(destination_input).resolve()
    destination_assets = destination / "assets"
    if _is_link_like(destination_assets):
        raise ValueError("asset destination contains a symbolic link")
    resolved_destination_assets = destination_assets.resolve()
    if not _under_root(resolved_destination_assets, destination):
        raise ValueError("asset destination escapes its root")
    expected_names = {relative.parts[1] for relative, _source in sources}
    if destination_assets.is_dir():
        for child in destination_assets.iterdir():
            if _is_link_like(child) or not child.is_file():
                raise ValueError("asset destination contains an unexpected entry")
            if child.name not in expected_names:
                child.unlink()

    for relative, source in sources:
        target = destination.joinpath(*relative.parts)
        if _path_has_symlink(destination, relative):
            raise ValueError("asset destination contains a symbolic link")
        resolved_target = target.resolve()
        if not _under_root(resolved_target, destination):
            raise ValueError("asset destination escapes its root")
        target.parent.mkdir(parents=True, exist_ok=True)
        if _is_link_like(target):
            raise ValueError("asset destination contains a symbolic link")
        shutil.copy2(source, target)

    write_asset_manifest(destination, normalized_assets)
    return destination


def read_asset_metadata(asset_root: str | Path, asset_id: str) -> dict | None:
    """Read one asset's metadata without exposing arbitrary filesystem paths."""

    _validate_asset_id(asset_id)
    for asset in _read_manifest_assets(Path(asset_root).expanduser(), strict=False):
        if asset.get("asset_id") == asset_id:
            return dict(asset)
    return None


def resolve_asset_path(asset_root: str | Path, asset_id: str) -> Path:
    """Resolve an available asset without reading the potentially large bytes."""
    metadata = read_asset_metadata(asset_root, asset_id)
    if (
        not metadata
        or not metadata.get("available")
        or not metadata.get("relative_path")
    ):
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable")
    root_input = Path(asset_root).expanduser()
    if _is_link_like(root_input):
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable")
    root = root_input.resolve()
    try:
        relative = _validated_relative_asset_path(metadata["relative_path"])
    except ValueError as exc:
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable") from exc
    if _path_has_symlink(root, relative):
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable")
    path = root.joinpath(*relative.parts).resolve()
    if not _under_root(path, root) or not path.is_file():
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable")
    return path


def read_asset_bytes(asset_root: str | Path, asset_id: str) -> bytes:
    """Read staged/published bytes after validating the manifest path."""

    return resolve_asset_path(asset_root, asset_id).read_bytes()


def read_asset(asset_root: str | Path, asset_id: str) -> tuple[dict, bytes]:
    """Read one available asset without returning any filesystem path.

    The manifest remains the authority for both availability and the bytes that
    may be read.  ``relative_path`` is intentionally removed from the returned
    metadata so service callers cannot accidentally expose an internal layout.
    """

    metadata = read_asset_metadata(asset_root, asset_id)
    if not metadata or not metadata.get("available"):
        raise FileNotFoundError(f"Asset '{asset_id}' is unavailable")
    payload = dict(metadata)
    payload.pop("relative_path", None)
    payload.pop("source_path", None)
    payload.pop("img_path", None)
    return payload, read_asset_bytes(asset_root, asset_id)

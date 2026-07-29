"""Recoverable checkpoints for deterministic MinerU PDF parsing.

The checkpoint is keyed only by the lowercase SHA-256 of the uploaded source.
It stores a JSON-safe parser result and the parser's staged assets outside the
document publication transaction, so an incomplete enrichment pass can resume
without publishing a partial document.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4


_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _is_link_like(path: Path) -> bool:
    try:
        return path.is_symlink() or (
            hasattr(path, "is_junction") and path.is_junction()
        )
    except OSError:
        return True


def _source_digest(source_hash: str) -> str:
    if not isinstance(source_hash, str):
        raise TypeError("source_hash must be a SHA-256 string")
    digest = source_hash.removeprefix("sha256:")
    if _SHA256_RE.fullmatch(digest) is None:
        raise ValueError("source_hash must be a lowercase SHA-256 string")
    return digest


def _require_plain_directory(path: Path, label: str) -> None:
    if _is_link_like(path):
        raise ValueError(f"{label} must not be a symbolic link")
    if not path.is_dir():
        raise ValueError(f"{label} must be a directory")


def _reject_links(root: Path, label: str) -> None:
    _require_plain_directory(root, label)
    for entry in root.rglob("*"):
        if _is_link_like(entry):
            raise ValueError(f"{label} must not contain symbolic links")


def _restore_assets_atomically(source: Path, target: Path) -> None:
    temporary = Path(
        tempfile.mkdtemp(prefix=".checkpoint-assets.tmp-", dir=target.parent)
    )
    target_removed = False
    try:
        shutil.copytree(source, temporary, dirs_exist_ok=True)
        target.rmdir()
        target_removed = True
        try:
            os.replace(temporary, target)
            target_removed = False
        except BaseException:
            target.mkdir()
            target_removed = False
            raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        if target_removed and not target.exists():
            target.mkdir()


class ParseCheckpoint:
    """Persist one source-addressed parsing checkpoint below a private root."""

    def __init__(self, root: str | Path, source_hash: str) -> None:
        if isinstance(root, str) and not root.strip():
            raise ValueError("checkpoint root must be a non-empty path")
        if not isinstance(root, (str, Path)):
            raise TypeError("checkpoint root must be a string or Path")
        self.root = Path(root).expanduser().resolve(strict=False)
        self.source_hash = _source_digest(source_hash)
        self.directory = self.root / self.source_hash

    @property
    def result_path(self) -> Path:
        return self.directory / "result.json"

    @property
    def assets_path(self) -> Path:
        return self.directory / "assets"

    def _ensure_root(self) -> None:
        if self.root.exists() or _is_link_like(self.root):
            _require_plain_directory(self.root, "checkpoint root")
            return
        self.root.mkdir(parents=True)
        _require_plain_directory(self.root, "checkpoint root")

    def load(self, assets_target: str | Path | None = None) -> dict | None:
        """Load a checkpoint and restore its staged assets when present.

        Malformed checkpoint data is quarantined and treated as a cache miss.
        The caller-provided asset target must be empty so restored and newly
        parsed assets can never be mixed.
        """

        target = None
        if assets_target is not None:
            target = Path(assets_target).expanduser()
            if target.exists() or _is_link_like(target):
                _require_plain_directory(target, "checkpoint asset target")
                if any(target.iterdir()):
                    raise ValueError("checkpoint asset target must be empty")
            else:
                target.mkdir(parents=True)
                _require_plain_directory(target, "checkpoint asset target")

        if not self.directory.exists() and not _is_link_like(self.directory):
            return None

        try:
            _require_plain_directory(self.directory, "checkpoint directory")
            if _is_link_like(self.result_path) or not self.result_path.is_file():
                raise ValueError("checkpoint result.json must be a regular file")
            result = json.loads(self.result_path.read_text(encoding="utf-8"))
            if not isinstance(result, dict):
                raise ValueError("checkpoint result.json must contain an object")

            if not self.assets_path.exists() and not _is_link_like(self.assets_path):
                raise ValueError("checkpoint assets directory is missing")
            _reject_links(self.assets_path, "checkpoint assets")
        except (json.JSONDecodeError, TypeError, UnicodeError, ValueError) as exc:
            self.quarantine(f"{type(exc).__name__}: {exc}")
            return None
        if target is not None:
            _restore_assets_atomically(self.assets_path, target)
        return result

    def save(
        self,
        result: dict,
        assets_source: str | Path | None = None,
    ) -> None:
        """Atomically replace the active checkpoint with ``result`` and assets."""

        if not isinstance(result, dict):
            raise TypeError("checkpoint result must be a dictionary")
        encoded = json.dumps(
            result,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")

        source = None
        if assets_source is not None:
            source = Path(assets_source).expanduser()
            _reject_links(source, "checkpoint asset source")

        self._ensure_root()
        temporary = Path(
            tempfile.mkdtemp(prefix=".tmp-", dir=self.root)
        )
        backup: Path | None = None
        try:
            (temporary / "result.json").write_bytes(encoded)
            if source is None:
                (temporary / "assets").mkdir()
            else:
                shutil.copytree(source, temporary / "assets")

            if self.directory.exists() or _is_link_like(self.directory):
                _require_plain_directory(self.directory, "checkpoint directory")
                # Keep transaction-only names short.  Including the 64-character
                # source digest can push nested MinerU asset paths past the legacy
                # Windows MAX_PATH boundary during backup cleanup.
                backup = self.root / f".old-{uuid4().hex}"
                os.replace(self.directory, backup)
            try:
                os.replace(temporary, self.directory)
            except BaseException as install_error:
                if backup is not None and not self.directory.exists():
                    try:
                        os.replace(backup, self.directory)
                        backup = None
                    except BaseException as rollback_error:
                        raise RuntimeError(
                            "checkpoint install and rollback failed; previous "
                            f"checkpoint preserved at {backup}: "
                            f"install={install_error!r}; rollback={rollback_error!r}"
                        ) from rollback_error
                raise
            if backup is not None:
                shutil.rmtree(backup)
                backup = None
        finally:
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)

    def clear(self) -> None:
        """Remove the active checkpoint after complete document enrichment."""

        if not self.directory.exists() and not _is_link_like(self.directory):
            return
        _require_plain_directory(self.directory, "checkpoint directory")
        shutil.rmtree(self.directory)

    def quarantine(self, reason: str) -> Path | None:
        """Move an invalid active checkpoint aside for later diagnosis."""

        if not self.directory.exists() and not _is_link_like(self.directory):
            return None
        self._ensure_root()
        _require_plain_directory(self.directory, "checkpoint directory")
        quarantine_root = self.root / ".quarantine"
        if quarantine_root.exists() or _is_link_like(quarantine_root):
            _require_plain_directory(quarantine_root, "checkpoint quarantine")
        else:
            quarantine_root.mkdir()
        destination = quarantine_root / f"{self.source_hash}-{uuid4().hex}"
        os.replace(self.directory, destination)
        diagnostic = str(reason)[:2000].encode("ascii", errors="backslashreplace")
        (destination / "reason.txt").write_bytes(diagnostic)
        return destination


__all__ = ["ParseCheckpoint"]

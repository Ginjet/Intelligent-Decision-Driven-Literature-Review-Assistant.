"""Static frontend path resolution for the local gateway."""

from __future__ import annotations

import os
from pathlib import Path


def frontend_directory(value: str | Path | None = None) -> Path:
    configured = value or os.environ.get("PAGEINDEX_AGENT_FRONTEND_DIR")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / "ui" / "history_component_frontend" / "dist"


def frontend_ready(value: str | Path | None = None) -> bool:
    root = frontend_directory(value)
    return root.is_dir() and (root / "index.html").is_file()


__all__ = ["frontend_directory", "frontend_ready"]

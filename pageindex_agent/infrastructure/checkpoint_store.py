"""Versioned, integrity-checked checkpoint serialization."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


SCHEMA_VERSION = 1


class CheckpointError(ValueError):
    """Raised when a checkpoint cannot be trusted for recovery."""


def _canonical(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def serialize_checkpoint(
    state: Mapping[str, Any],
    *,
    attempt_id: str,
    revision_fingerprint: str,
    schema_version: int = SCHEMA_VERSION,
) -> dict[str, Any]:
    if schema_version != SCHEMA_VERSION:
        raise CheckpointError("unsupported checkpoint schema version")
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "attempt_id": attempt_id,
        "revision_fingerprint": revision_fingerprint,
        "state": dict(state),
    }
    payload["digest"] = hashlib.sha256(_canonical(payload)).hexdigest()
    return payload


def restore_checkpoint(
    payload: Mapping[str, Any],
    *,
    attempt_id: str,
    revision_fingerprint: str,
) -> dict[str, Any]:
    candidate = dict(payload)
    if candidate.get("schema_version") != SCHEMA_VERSION:
        raise CheckpointError("unsupported checkpoint schema version")
    if candidate.get("attempt_id") != attempt_id:
        raise CheckpointError("checkpoint belongs to another attempt")
    if candidate.get("revision_fingerprint") != revision_fingerprint:
        raise CheckpointError("checkpoint revision is stale")
    digest = candidate.pop("digest", None)
    if not isinstance(digest, str) or digest != hashlib.sha256(_canonical(candidate)).hexdigest():
        raise CheckpointError("checkpoint digest is invalid")
    state = candidate.get("state")
    if not isinstance(state, dict):
        raise CheckpointError("checkpoint state is invalid")
    return state


__all__ = ["CheckpointError", "SCHEMA_VERSION", "restore_checkpoint", "serialize_checkpoint"]

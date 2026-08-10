"""Read-only projection of a completed Attempt's real Observations.

Opens the isolated Agent SQLite as read-only, loads the final checkpoint for
one attempt, validates its integrity, and projects only real Observations
(``markdown_lines``, ``pdf_page``, ``visual_finding``) into Ragas
``retrieved_contexts`` in creation order.  Navigation candidates, tree
summaries, locators, search result sets, and placeholder visual parents are
excluded.  Never falls back to citation previews, PDFs, or gold evidence.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .dataset import CollectedCase

# Observation source kinds that may become retrieved contexts.
_ACCEPTED_SOURCE_KINDS = frozenset({"markdown_lines", "pdf_page", "visual_finding"})
# Parent/visual-only kinds that are never themselves contexts.
_EXCLUDED_SOURCE_KINDS = frozenset(
    {
        "rendered_page",
        "asset",
        "search_result_set",
        "pageindex",
    }
)
# metadata/locator keys that must never leak into a retrieved context.
_NAVIGATION_MARKERS = (
    "handle",
    "locator",
    "tree_summary",
    "navigation",
    "search_result_set",
)


class ProjectionError(ValueError):
    """Raised when a checkpoint cannot be trusted for projection."""


def _checkpoint_digest_valid(
    state: Mapping[str, Any],
    digest: str,
    *,
    attempt_id: str,
    revision_fingerprint: str,
) -> bool:
    """Recompute the checkpoint digest exactly as the repository does.

    The digest is computed over the checkpoint_store envelope whose
    ``schema_version`` is the store SCHEMA_VERSION (1) and whose
    ``revision_fingerprint``/``attempt_id`` are the envelope values recorded on
    the checkpoints row, while ``state`` is the inner ResearchCheckpointState
    (which carries its own schema_version=2).
    """
    import hashlib

    from pageindex_agent.infrastructure.checkpoint_store import SCHEMA_VERSION

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "attempt_id": attempt_id,
        "revision_fingerprint": revision_fingerprint,
        "state": state,
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest() == digest


def _normalize_text(value: str) -> str:
    """Lossless newline normalization for serialized Observation text."""
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _is_navigation_artifact(observation: Mapping[str, Any]) -> bool:
    source_ref = observation.get("source_ref")
    if isinstance(source_ref, Mapping):
        for key in source_ref:
            if any(marker in key.casefold() for marker in _NAVIGATION_MARKERS):
                return True
    metadata = observation.get("metadata")
    if isinstance(metadata, Mapping):
        for key in metadata:
            if any(marker in key.casefold() for marker in _NAVIGATION_MARKERS):
                return True
    return False


class CheckpointProjector:
    """Open the isolated Agent SQLite and project one attempt's checkpoint."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        if not self.db_path.is_file():
            raise ProjectionError(f"Agent SQLite does not exist: {self.db_path}")
        self._connection = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        self._connection.row_factory = sqlite3.Row

    def close(self) -> None:
        self._connection.close()

    def load_latest_checkpoint(self, attempt_id: str) -> Mapping[str, Any] | None:
        row = self._connection.execute(
            "SELECT * FROM checkpoints WHERE attempt_id=? ORDER BY sequence DESC LIMIT 1",
            (attempt_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "checkpoint_id": row["checkpoint_id"],
            "attempt_id": row["attempt_id"],
            "sequence": int(row["sequence"]),
            "schema_version": int(row["schema_version"]),
            "revision_fingerprint": row["revision_fingerprint"],
            "state_json": row["state_json"],
            "digest": row["digest"],
            "created_at": row["created_at"],
        }

    def latest_attempt_status(self, attempt_id: str) -> str | None:
        row = self._connection.execute(
            "SELECT status FROM attempts WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        return str(row["status"]) if row is not None else None

    def project(
        self,
        attempt_id: str,
        *,
        expected_turn_id: str | None = None,
        expected_conversation_id: str | None = None,
    ) -> dict[str, Any]:
        """Return a projection dict for one attempt's final checkpoint.

        Raises ProjectionError on any integrity or attribution failure; the
        collector converts that into ``evidence_unavailable`` and never falls
        back to a substitute context source.
        """
        from pageindex_agent.infrastructure.checkpoint_store import SCHEMA_VERSION

        attempt_status = self.latest_attempt_status(attempt_id)
        if attempt_status not in {"completed", "error"}:
            raise ProjectionError(
                f"attempt {attempt_id} is not in a completed state (status={attempt_status!r})"
            )
        checkpoint = self.load_latest_checkpoint(attempt_id)
        if checkpoint is None:
            raise ProjectionError(f"no checkpoint found for attempt {attempt_id}")
        try:
            state = json.loads(str(checkpoint["state_json"]))
        except (json.JSONDecodeError, TypeError) as exc:
            raise ProjectionError("checkpoint state is not valid JSON") from exc
        if not isinstance(state, Mapping):
            raise ProjectionError("checkpoint state is not an object")
        if checkpoint["schema_version"] != SCHEMA_VERSION:
            raise ProjectionError("checkpoint envelope schema version is unsupported")
        if state.get("attempt_id") != attempt_id:
            raise ProjectionError("checkpoint belongs to another attempt")
        if not _checkpoint_digest_valid(
            state,
            str(checkpoint["digest"]),
            attempt_id=attempt_id,
            revision_fingerprint=str(checkpoint["revision_fingerprint"]),
        ):
            raise ProjectionError("checkpoint digest is invalid")
        if expected_turn_id is not None and state.get("turn_id") != expected_turn_id:
            raise ProjectionError("checkpoint belongs to another turn")
        if expected_conversation_id is not None and state.get("conversation_id") != expected_conversation_id:
            raise ProjectionError("checkpoint belongs to another conversation")
        try:
            from pageindex_agent.research.checkpoint import ResearchCheckpointState

            ResearchCheckpointState.model_validate(state)
        except ValidationError as exc:
            raise ProjectionError("checkpoint state schema is invalid") from exc
        if state.get("protocol_fingerprint") in (None, "", "unconfigured"):
            raise ProjectionError("checkpoint protocol fingerprint is unconfigured")

        raw_observations = state.get("state", {}).get("observations", [])
        if not isinstance(raw_observations, list):
            raise ProjectionError("checkpoint observations are invalid")
        contexts: list[str] = []
        context_ids: list[str] = []
        audit: list[dict[str, Any]] = []
        for observation in raw_observations:
            if not isinstance(observation, Mapping):
                continue
            source_kind = str(observation.get("source_kind", ""))
            if source_kind not in _ACCEPTED_SOURCE_KINDS:
                continue
            if _is_navigation_artifact(observation):
                continue
            text = str(observation.get("text", "")).strip()
            if not text:
                continue
            normalized = _normalize_text(text)
            observation_id = str(observation.get("observation_id", ""))
            source_ref = dict(observation.get("source_ref") or {})
            metadata = dict(observation.get("metadata") or {})
            document_revision = source_ref.get("document_revision", "")
            if source_kind == "visual_finding":
                marker = "[visual_finding_text] "
                normalized = marker + normalized
            contexts.append(normalized)
            context_ids.append(observation_id)
            audit.append(
                {
                    "observation_id": observation_id,
                    "source_kind": source_kind,
                    "document_revision": document_revision,
                    "doc_id": source_ref.get("doc_id", ""),
                    "parent_observation_id": source_ref.get("parent_observation_id")
                    or metadata.get("parent_observation_id"),
                    "finding_type": metadata.get("finding_type"),
                }
            )
        if not contexts:
            raise ProjectionError("no verifiable observations in final checkpoint")
        return {
            "retrieved_contexts": contexts,
            "retrieved_context_ids": context_ids,
            "retrieved_audit": audit,
            "checkpoint_digest": str(checkpoint["digest"]),
            "checkpoint_revision_fingerprint": str(checkpoint["revision_fingerprint"]),
        }


def project_collected_case(
    projector: CheckpointProjector,
    collected: CollectedCase,
) -> CollectedCase:
    """Attach real Observations to a completed case, or mark evidence unavailable."""
    if collected.record_status != "completed":
        return collected
    try:
        projection = projector.project(
            collected.attempt_id,
            expected_turn_id=collected.turn_id,
            expected_conversation_id=collected.conversation_id,
        )
    except ProjectionError as exc:
        return collected.model_copy(
            update={
                "record_status": "evidence_unavailable",
                "error_code": "checkpoint_projection_failed",
                "error_message": str(exc)[:500],
            }
        )
    return collected.model_copy(
        update={
            "retrieved_contexts": projection["retrieved_contexts"],
            "retrieved_context_ids": projection["retrieved_context_ids"],
            "retrieved_audit": projection["retrieved_audit"],
            "checkpoint_digest": projection["checkpoint_digest"],
            "checkpoint_revision_fingerprint": projection["checkpoint_revision_fingerprint"],
        }
    )


__all__ = [
    "CheckpointProjector",
    "ProjectionError",
    "project_collected_case",
]

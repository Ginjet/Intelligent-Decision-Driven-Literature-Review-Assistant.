from __future__ import annotations

import pytest

from pageindex_agent.infrastructure.checkpoint_store import (
    CheckpointError,
    restore_checkpoint,
    serialize_checkpoint,
)


def test_checkpoint_round_trip_and_revision_guard():
    checkpoint = serialize_checkpoint(
        {"observations": [{"id": "obs_1"}]},
        attempt_id="attempt_1",
        revision_fingerprint="sha256:" + "a" * 64,
    )
    assert restore_checkpoint(
        checkpoint,
        attempt_id="attempt_1",
        revision_fingerprint="sha256:" + "a" * 64,
    ) == {"observations": [{"id": "obs_1"}]}

    with pytest.raises(CheckpointError, match="stale"):
        restore_checkpoint(
            checkpoint,
            attempt_id="attempt_1",
            revision_fingerprint="sha256:" + "b" * 64,
        )


def test_checkpoint_digest_rejects_mutation():
    checkpoint = serialize_checkpoint(
        {"ledger": {"status": "open"}},
        attempt_id="attempt_2",
        revision_fingerprint="revision-2",
    )
    checkpoint["state"] = {"ledger": {"status": "closed"}}
    with pytest.raises(CheckpointError, match="digest"):
        restore_checkpoint(
            checkpoint,
            attempt_id="attempt_2",
            revision_fingerprint="revision-2",
        )

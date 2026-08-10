"""Contract tests for real Observation projection from completed checkpoints."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from evaluation.checkpoint_projection import CheckpointProjector, ProjectionError
from evaluation.dataset import CollectedCase


def test_projection_keeps_order_and_types(checkpoint_db: Path) -> None:
    projector = CheckpointProjector(checkpoint_db)
    try:
        projection = projector.project(
            "attempt_turn_0001_001",
            expected_turn_id="turn_0001",
            expected_conversation_id="conversation_0001",
        )
    finally:
        projector.close()
    # Order preserved: markdown_lines, pdf_page, visual_finding.
    assert projection["retrieved_context_ids"] == ["obs_001", "obs_002", "obs_004"]
    assert projection["retrieved_contexts"][0] == "DeepWalk uses random walks to learn representations."
    assert projection["retrieved_contexts"][1] == "A paragraph about short sentences and phrases."
    # visual finding is marked and keeps its parent locator
    assert projection["retrieved_contexts"][2].startswith("[visual_finding_text] ")
    assert projection["retrieved_audit"][2]["parent_observation_id"] == "obs_003"
    assert projection["retrieved_audit"][2]["finding_type"] == "description"
    # rendered_page placeholder and search_result_set are excluded
    assert "Visual page evidence" not in projection["retrieved_contexts"]
    assert all("search result candidate" not in text for text in projection["retrieved_contexts"])


def test_projection_requires_completed_attempt(checkpoint_db: Path) -> None:
    connection = sqlite3.connect(checkpoint_db)
    connection.execute("UPDATE attempts SET status='running' WHERE attempt_id=?", ("attempt_turn_0001_001",))
    connection.commit()
    connection.close()
    projector = CheckpointProjector(checkpoint_db)
    try:
        with pytest.raises(ProjectionError, match="not in a completed"):
            projector.project("attempt_turn_0001_001")
    finally:
        projector.close()


def test_projection_rejects_attempt_mismatch(checkpoint_db: Path) -> None:
    # A checkpoint row whose inner state claims a different attempt is rejected.
    import sqlite3

    connection = sqlite3.connect(checkpoint_db)
    row = connection.execute(
        "SELECT state_json, digest, schema_version, revision_fingerprint FROM checkpoints WHERE attempt_id=?",
        ("attempt_turn_0001_001",),
    ).fetchone()
    state = json.loads(row[0])
    state["attempt_id"] = "attempt_turn_0001_001"
    connection.execute(
        "INSERT INTO attempts VALUES (?, ?, 1, NULL, 'initial', 'fp', 'completed', '{}', NULL, NULL, NULL, 'now', NULL)",
        ("attempt_other_001", "turn_other"),
    )
    # A checkpoint row keyed by attempt_other_001 whose inner state claims a
    # different attempt id must fail the attempt attribution check.
    connection.execute(
        "INSERT INTO checkpoints VALUES (?, ?, 1, ?, ?, ?, ?, 'now')",
        (
            "checkpoint_mismatch",
            "attempt_other_001",
            row[2],
            row[3],
            row[0],
            row[1],
        ),
    )
    connection.commit()
    connection.close()
    projector = CheckpointProjector(checkpoint_db)
    try:
        with pytest.raises(ProjectionError, match="another attempt"):
            projector.project("attempt_other_001")
    finally:
        projector.close()


def test_projection_rejects_digest_mutation(checkpoint_db: Path) -> None:
    connection = sqlite3.connect(checkpoint_db)
    row = connection.execute(
        "SELECT state_json FROM checkpoints WHERE attempt_id=?",
        ("attempt_turn_0001_001",),
    ).fetchone()
    state = json.loads(row[0])
    state["state"]["observations"][0]["text"] = "MUTATED"
    connection.execute(
        "UPDATE checkpoints SET state_json=? WHERE attempt_id=?",
        (json.dumps(state, ensure_ascii=False), "attempt_turn_0001_001"),
    )
    connection.commit()
    connection.close()
    projector = CheckpointProjector(checkpoint_db)
    try:
        with pytest.raises(ProjectionError, match="digest"):
            projector.project("attempt_turn_0001_001")
    finally:
        projector.close()


def test_projection_marks_evidence_unavailable_when_absent(tmp_path: Path) -> None:
    db = _empty_db(tmp_path)
    connection = sqlite3.connect(db)
    connection.execute(
        "INSERT INTO attempts VALUES (?, ?, 1, NULL, 'initial', 'fp', 'completed', '{}', NULL, NULL, NULL, 'now', NULL)",
        ("attempt_x_001", "turn_x"),
    )
    connection.commit()
    connection.close()
    projector = CheckpointProjector(db)
    try:
        with pytest.raises(ProjectionError, match="no checkpoint"):
            projector.project("attempt_x_001")
    finally:
        projector.close()


def _empty_db(tmp_path: Path) -> Path:
    db = tmp_path / "empty.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE attempts (
            attempt_id TEXT PRIMARY KEY, turn_id TEXT, attempt_number INTEGER,
            source_attempt_id TEXT, resume_reason TEXT, protocol_fingerprint TEXT,
            status TEXT, profile_snapshot_json TEXT, checkpoint_ref TEXT,
            error_code TEXT, error_message TEXT, started_at TEXT, finished_at TEXT
        );
        CREATE TABLE checkpoints (
            checkpoint_id TEXT PRIMARY KEY, attempt_id TEXT, sequence INTEGER,
            schema_version INTEGER, revision_fingerprint TEXT, state_json TEXT,
            digest TEXT, created_at TEXT
        );
        """
    )
    connection.close()
    return db


def test_context_ids_map_one_to_one_to_checkpoint(checkpoint_db: Path) -> None:
    connection = sqlite3.connect(checkpoint_db)
    row = connection.execute(
        "SELECT state_json FROM checkpoints WHERE attempt_id=?",
        ("attempt_turn_0001_001",),
    ).fetchone()
    state = json.loads(row[0])
    connection.close()
    obs_ids = [item["observation_id"] for item in state["state"]["observations"] if item["source_kind"] in {"markdown_lines", "pdf_page", "visual_finding"}]
    projector = CheckpointProjector(checkpoint_db)
    try:
        projection = projector.project("attempt_turn_0001_001")
    finally:
        projector.close()
    assert projection["retrieved_context_ids"] == obs_ids


def test_project_collected_case_marks_evidence_unavailable(checkpoint_db: Path, tmp_path: Path) -> None:
    projector = CheckpointProjector(checkpoint_db)
    case = CollectedCase(
        case_id="Q0001",
        question_zh="q",
        conversation_id="conversation_other",
        turn_id="turn_other",
        attempt_id="attempt_turn_0001_001",
        gateway_status="completed",
        record_status="completed",
    )
    projected = __import__("evaluation.checkpoint_projection", fromlist=["project_collected_case"]).project_collected_case(projector, case)
    projector.close()
    assert projected.record_status == "evidence_unavailable"
    assert projected.error_code == "checkpoint_projection_failed"

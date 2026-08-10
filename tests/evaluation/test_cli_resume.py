"""CLI resume-gate tests: non-empty run directories are resumable."""

from __future__ import annotations

import argparse
import functools
import json
from pathlib import Path

import pytest

from evaluation.cli import _prepare_collect_args
from evaluation.config import EvaluationError
from evaluation.isolation import ensure_run_dirs


def _args(tmp_path: Path, dataset: Path, manifest: Path, run_id: str = "run-1") -> argparse.Namespace:
    return argparse.Namespace(
        dataset=str(dataset),
        manifest=str(manifest),
        corpus_root=str(tmp_path),
        case_id=[],
        case_id_file=None,
        limit=None,
        run_id=run_id,
        output_root=str(tmp_path / "out"),
        case_timeout_seconds=600.0,
        poll_interval_seconds=2.0,
    )


def _pin_run_dirs_to_tmp(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "evaluation.cli.ensure_run_dirs",
        functools.partial(ensure_run_dirs, repo_root=tmp_path),
    )


def test_prepare_collect_accepts_matching_run_directory(
    tmp_path: Path, sample_gold: Path, sample_manifest: Path, monkeypatch
) -> None:
    _pin_run_dirs_to_tmp(tmp_path, monkeypatch)
    args = _args(tmp_path, sample_gold, sample_manifest)
    _cases, dataset_sha256, corpus_sha256, manifest, run_dir = _prepare_collect_args(args)

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "cases.jsonl").write_text("", encoding="utf-8")
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "protocol_version": manifest.protocol_version,
                "evaluation_protocol_version": manifest.evaluation_protocol_version,
                "dataset_sha256": dataset_sha256,
                "corpus_sha256": corpus_sha256,
                "git_revision": "abc1234",
                "started_at": "2026-08-08T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    cases, dataset_sha256_2, corpus_sha256_2, manifest_2, run_dir_2 = _prepare_collect_args(args)
    assert run_dir_2 == run_dir
    assert len(cases) == 3
    assert dataset_sha256_2 == dataset_sha256
    assert corpus_sha256_2 == corpus_sha256
    assert manifest_2.started_at == "2026-08-08T00:00:00+00:00"


def test_prepare_collect_rejects_changed_corpus_fingerprint(
    tmp_path: Path, sample_gold: Path, sample_manifest: Path, monkeypatch
) -> None:
    _pin_run_dirs_to_tmp(tmp_path, monkeypatch)
    args = _args(tmp_path, sample_gold, sample_manifest)
    _cases, dataset_sha256, _corpus_sha256, manifest, run_dir = _prepare_collect_args(args)

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "protocol_version": manifest.protocol_version,
                "evaluation_protocol_version": manifest.evaluation_protocol_version,
                "dataset_sha256": dataset_sha256,
                "corpus_sha256": "Z" * 64,
                "git_revision": "abc1234",
                "started_at": "2026-08-08T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(EvaluationError, match="corpus fingerprint changed"):
        _prepare_collect_args(args)


def test_prepare_collect_rejects_changed_dataset_fingerprint(
    tmp_path: Path, sample_gold: Path, sample_manifest: Path, monkeypatch
) -> None:
    _pin_run_dirs_to_tmp(tmp_path, monkeypatch)
    args = _args(tmp_path, sample_gold, sample_manifest)
    _cases, _dataset_sha256, corpus_sha256, manifest, run_dir = _prepare_collect_args(args)

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "protocol_version": manifest.protocol_version,
                "evaluation_protocol_version": manifest.evaluation_protocol_version,
                "dataset_sha256": "X" * 64,
                "corpus_sha256": corpus_sha256,
                "git_revision": "abc1234",
                "started_at": "2026-08-08T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(EvaluationError, match="dataset fingerprint changed"):
        _prepare_collect_args(args)


def test_prepare_collect_rejects_mismatched_run_id(
    tmp_path: Path, sample_gold: Path, sample_manifest: Path, monkeypatch
) -> None:
    _pin_run_dirs_to_tmp(tmp_path, monkeypatch)
    args = _args(tmp_path, sample_gold, sample_manifest)
    _cases, dataset_sha256, corpus_sha256, manifest, run_dir = _prepare_collect_args(args)

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "other-run",
                "protocol_version": manifest.protocol_version,
                "evaluation_protocol_version": manifest.evaluation_protocol_version,
                "dataset_sha256": dataset_sha256,
                "corpus_sha256": corpus_sha256,
                "git_revision": "abc1234",
                "started_at": "2026-08-08T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(EvaluationError, match="mismatched run_id"):
        _prepare_collect_args(args)

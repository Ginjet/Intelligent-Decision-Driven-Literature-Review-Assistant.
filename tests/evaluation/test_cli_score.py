"""CLI score-path contract tests: overwrite re-score bumps the protocol."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from evaluation.dataset import EVALUATION_PROTOCOL_VERSION


def _score_args(
    tmp_path: Path,
    *,
    overwrite: bool,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="score",
        config="config/ragas-evaluation.toml",
        profile=None,
        env_file=None,
        run_id="run-test",
        output_root=str(tmp_path),
        dataset=str(tmp_path / "gold.json"),
        evaluator_model=None,
        base_url=None,
        request_timeout_seconds=None,
        max_concurrency=None,
        provider_retries=None,
        only_case=None,
        overwrite_score=overwrite,
    )


def _run_dir(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run-test"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run-test",
                "protocol_version": "ragas-evaluation-protocol.v1",
                "evaluation_protocol_version": "ragas-0.4.3-collections.v1",
                "started_at": "2026-08-08T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "cases.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "gold.json").write_text('{"test_cases": []}', encoding="utf-8")
    return run_dir


@pytest.mark.parametrize("overwrite", [True, False])
def test_score_impl_bumps_manifest_protocol_only_on_overwrite(
    monkeypatch,
    tmp_path: Path,
    overwrite: bool,
) -> None:
    from evaluation import cli

    run_dir = _run_dir(tmp_path)
    published: dict[str, str] = {}

    def fake_score_run(**kwargs):
        return [], {"completed": 0}, "{}"

    monkeypatch.setattr("evaluation.scorer.score_run", fake_score_run)

    def fake_publish_report(*, run_dir, manifest, cases, scores):
        published["version"] = manifest.evaluation_protocol_version

    monkeypatch.setattr(cli, "publish_report", fake_publish_report)
    monkeypatch.setattr(cli, "_load_cases_for_report", lambda run_dir: [])

    args = _score_args(tmp_path, overwrite=overwrite)
    assert cli._score_impl(args) == 0

    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    expected = EVALUATION_PROTOCOL_VERSION if overwrite else "ragas-0.4.3-collections.v1"
    assert manifest["evaluation_protocol_version"] == expected
    # The report must be generated with the same version so report.md and the
    # manifest never diverge.
    assert published["version"] == expected

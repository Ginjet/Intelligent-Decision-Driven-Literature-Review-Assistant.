from __future__ import annotations

import json
from pathlib import Path

from evaluation.question_reference.cli import main

from question_reference_fixtures import (
    FakeProvider,
    rewrite_decision,
    validation_decision,
    write_fixtures,
)


AGENT_TOML = """
active_profile = "opencode-deepseek-v4-flash"

[pageindex]
base_url = "http://127.0.0.1:8000"

[storage]
sqlite_path = ".local/runtime/agent/agent.db"

[runtime]
max_actions = 24

[profiles.opencode-deepseek-v4-flash]
provider = "openai-compatible"
model = "deepseek-v4-flash"
base_url = "https://opencode.ai/zen/go/v1"
wire_api = "responses"
credential_env = "DEEPSEEK_API_KEY"
structured_output = true
tool_calling = true
vision = false
reasoning_mode = "fast"
context_window_tokens = 1000000
cache_mode = "provider_default"
"""


def _paths(tmp_path: Path, case_count: int = 115) -> tuple[Path, Path, Path]:
    dataset_path, manifest_path = write_fixtures(tmp_path, case_count=case_count)
    config_path = tmp_path / "agent.toml"
    config_path.write_text(AGENT_TOML, encoding="utf-8")
    return dataset_path, manifest_path, config_path


def test_dry_run_requires_no_provider(tmp_path, capsys):
    dataset_path, manifest_path, config_path = _paths(tmp_path)

    code = main(
        [
            "--config",
            str(config_path),
            "--dataset",
            str(dataset_path),
            "--manifest",
            str(manifest_path),
            "run",
            "--dry-run",
        ]
    )

    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["case_count"] == 115
    assert output["estimated_rewrite_calls"] == 115


def test_cli_run_and_status_with_fake_provider(tmp_path, capsys, monkeypatch):
    dataset_path, manifest_path, config_path = _paths(tmp_path)
    provider = FakeProvider(
        rewrite_script=[{"parsed": rewrite_decision("Q0001")}],
        validation_script=[{"parsed": validation_decision("Q0001")}],
    )
    monkeypatch.setattr(
        "evaluation.question_reference.cli.load_question_reference_provider",
        lambda *args, **kwargs: (
            provider,
            {"profile_name": "opencode-deepseek-v4-flash"},
        ),
    )
    run_dir = tmp_path / "run"
    code = main(
        [
            "--config",
            str(config_path),
            "--dataset",
            str(dataset_path),
            "--manifest",
            str(manifest_path),
            "--run-dir",
            str(run_dir),
            "run",
            "--case-ids",
            "Q0001",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["results"]["Q0001"] == "passed"

    code = main(
        [
            "--config",
            str(config_path),
            "--dataset",
            str(dataset_path),
            "--manifest",
            str(manifest_path),
            "--run-dir",
            str(run_dir),
            "status",
        ]
    )
    assert code == 0
    status = json.loads(capsys.readouterr().out)
    assert status["passed"] == 1

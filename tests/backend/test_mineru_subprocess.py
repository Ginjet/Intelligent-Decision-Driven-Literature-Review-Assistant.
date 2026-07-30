from pathlib import Path
from unittest.mock import patch

from index_tree.infrastructure.parsing.pdf_backend import _run_mineru_backend


def test_mineru_subprocess_omits_blank_device_mode(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MINERU_DEVICE_MODE", "")

    with patch(
        "index_tree.infrastructure.parsing.pdf_backend.subprocess.run"
    ) as run:
        _run_mineru_backend("source.pdf", tmp_path, "pipeline", 8)

    env = run.call_args.kwargs["env"]
    assert "MINERU_DEVICE_MODE" not in env


def test_mineru_subprocess_preserves_explicit_device_mode(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("MINERU_DEVICE_MODE", "cuda:0")

    with patch(
        "index_tree.infrastructure.parsing.pdf_backend.subprocess.run"
    ) as run:
        _run_mineru_backend("source.pdf", tmp_path, "pipeline", 8)

    assert run.call_args.kwargs["env"]["MINERU_DEVICE_MODE"] == "cuda:0"

"""Run MinerU as one persistent service, parsing corpus PDFs one by one."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time
from collections.abc import Sequence
from urllib.error import URLError
from urllib.request import Request, urlopen

from index_tree.config import load_project_environment

from .dataset import sha256_file


class MinerUServiceError(RuntimeError):
    """Raised when the persistent MinerU service cannot finish a document."""


def _mineru_environment() -> dict[str, str]:
    env = os.environ.copy()
    project_environment = load_project_environment()
    for key in tuple(env):
        if key.startswith("MINERU_") or key == "HF_TOKEN":
            env.pop(key)
    for key, value in project_environment.items():
        if (
            key.startswith("MINERU_") or key == "HF_TOKEN"
        ) and isinstance(value, str):
            env[key] = value
    # MinerU 3.4.2 treats an explicitly empty value as an invalid torch device.
    if not env.get("MINERU_DEVICE_MODE", "").strip():
        env.pop("MINERU_DEVICE_MODE", None)
    return env


def _run_mineru(
    arguments: Sequence[str],
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["mineru", *arguments],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _completed_outputs(out_dir: Path, digests: Sequence[str]) -> set[str]:
    completed: set[str] = set()
    for digest in digests:
        output = out_dir / digest
        if output.is_dir() and any(output.rglob("*_content_list_v2.json")):
            completed.add(digest)
    return completed


def _wait_for_mineru_health(base_url: str, timeout_seconds: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(Request(base_url + "/health", method="GET"), timeout=2) as response:
                if 200 <= response.status < 300:
                    return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.5)
    raise MinerUServiceError(
        f"MinerU service did not become healthy at {base_url}"
    )


def run_mineru_serial(
    pdf_paths: Sequence[Path],
    batch_base: Path,
    *,
    backend: str = "pipeline",
    retries: int = 2,
    retry_backoff_seconds: float = 2.0,
) -> Path:
    """Parse each PDF through one persistent MinerU service.

    Outputs are cached under ``batch_base/out/<sha256>`` so the backend can
    reuse them without re-running MinerU.
    """

    batch_base = Path(batch_base)
    input_dir = batch_base / "input"
    out_dir = batch_base / "out"
    input_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    entries: list[tuple[str, str, Path, Path]] = []
    for index, pdf in enumerate(pdf_paths, start=1):
        pdf = Path(pdf)
        digest = sha256_file(pdf).lower()
        short_stem = f"p{index:02d}"
        staged = input_dir / f"{short_stem}.pdf"
        if not staged.exists() or staged.stat().st_size != pdf.stat().st_size:
            shutil.copy2(pdf, staged)
        entries.append((digest, short_stem, pdf, staged))

    digests = [digest for digest, _short_stem, _pdf, _staged in entries]
    env = _mineru_environment()

    from mineru.cli.api_client import LocalAPIServer

    server = LocalAPIServer()
    try:
        base_url = server.start()
        _wait_for_mineru_health(base_url)
        for digest, short_stem, _pdf, staged in entries:
            if digest in _completed_outputs(out_dir, [digest]):
                continue
            for attempt in range(retries + 1):
                completed_run = _run_mineru(
                    [
                        "-p",
                        str(staged),
                        "-o",
                        str(out_dir),
                        "-b",
                        backend,
                        "--api-url",
                        base_url,
                    ],
                    env,
                )
                parsed_dir = out_dir / digest
                short_dir = out_dir / short_stem
                if not parsed_dir.exists() and short_dir.is_dir():
                    parsed_dir.parent.mkdir(parents=True, exist_ok=True)
                    short_dir.rename(parsed_dir)
                if digest in _completed_outputs(out_dir, [digest]):
                    break
                if attempt < retries:
                    time.sleep(retry_backoff_seconds * (attempt + 1))
                else:
                    tail = "\n".join(completed_run.stderr.splitlines()[-40:])
                    raise MinerUServiceError(
                        f"MinerU failed for {staged.name}; tail:\n{tail}"
                    )
    finally:
        server.stop()

    completed = _completed_outputs(out_dir, digests)
    failed = [digest for digest in digests if digest not in completed]
    if failed:
        raise MinerUServiceError(
            "MinerU service did not produce output for: "
            + ", ".join(sorted(failed))
        )
    return out_dir


__all__ = ["MinerUServiceError", "run_mineru_serial"]

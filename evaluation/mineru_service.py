"""Run MinerU as one persistent service, parsing corpus PDFs one by one."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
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


def _parse_one(
    base_url: str,
    staged: Path,
    out_dir: Path,
    digest: str,
    short_stem: str,
    backend: str,
    env: dict[str, str],
    retries: int,
    retry_backoff_seconds: float,
) -> tuple[bool, subprocess.CompletedProcess[str] | None]:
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
            return True, completed_run
        if attempt < retries:
            time.sleep(retry_backoff_seconds * (attempt + 1))
    return False, completed_run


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
            ok, completed_run = _parse_one(
                base_url,
                staged,
                out_dir,
                digest,
                short_stem,
                backend,
                env,
                retries,
                retry_backoff_seconds,
            )
            if not ok:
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


def run_corpus_pipeline(
    pdf_entries: Sequence[tuple[str, Path]],
    batch_base: Path,
    backend_url: str,
    *,
    backend: str = "pipeline",
    retries: int = 2,
    retry_backoff_seconds: float = 2.0,
    enhance_workers: int = 30,
) -> dict[str, str]:
    """Parse PDFs serially and upload each as soon as its parse completes.

    Returns ``{source_file: doc_id}``.  MinerU runs in one persistent service
    while the backend enhances already-parsed documents concurrently.
    """

    batch_base = Path(batch_base)
    input_dir = batch_base / "input"
    out_dir = batch_base / "out"
    input_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    entries: list[tuple[str, Path, str, str, Path]] = []
    for index, (source_file, pdf_path) in enumerate(pdf_entries, start=1):
        pdf_path = Path(pdf_path)
        digest = sha256_file(pdf_path).lower()
        short_stem = f"p{index:02d}"
        staged = input_dir / f"{short_stem}.pdf"
        if not staged.exists() or staged.stat().st_size != pdf_path.stat().st_size:
            shutil.copy2(pdf_path, staged)
        entries.append((source_file, pdf_path, digest, short_stem, staged))

    env = _mineru_environment()
    task_queue: queue.Queue[tuple[str, Path] | None] = queue.Queue()
    failures: list[tuple[str, str]] = []
    failures_lock = threading.Lock()
    doc_map: dict[str, str] = {}

    from mineru.cli.api_client import LocalAPIServer

    server = LocalAPIServer()
    try:
        base_url = server.start()
        _wait_for_mineru_health(base_url)

        def producer() -> None:
            try:
                for source_file, _pdf_path, digest, short_stem, staged in entries:
                    if digest in _completed_outputs(out_dir, [digest]):
                        task_queue.put((source_file, _pdf_path))
                        continue
                    try:
                        ok, _completed_run = _parse_one(
                            base_url,
                            staged,
                            out_dir,
                            digest,
                            short_stem,
                            backend,
                            env,
                            retries,
                            retry_backoff_seconds,
                        )
                    except Exception as exc:
                        with failures_lock:
                            failures.append((source_file, str(exc)[:1000]))
                        continue
                    if not ok:
                        with failures_lock:
                            failures.append((source_file, "MinerU parse failed"))
                        continue
                    task_queue.put((source_file, _pdf_path))
            finally:
                for _ in range(enhance_workers):
                    task_queue.put(None)

        def consumer(_worker_id: int) -> None:
            from pageindex_agent.infrastructure.pageindex_http import (
                PageIndexHTTPClient,
            )

            client = PageIndexHTTPClient(backend_url, timeout_seconds=3600)
            try:
                while True:
                    item = task_queue.get()
                    if item is None:
                        break
                    source_file, pdf_path = item
                    last_error: Exception | None = None
                    try:
                        for attempt in range(retries + 1):
                            try:
                                descriptor = client.upload_document(
                                    pdf_path.name,
                                    pdf_path.read_bytes(),
                                    mode="auto",
                                )
                                normalized = source_file.replace("\\", "/")
                                with failures_lock:
                                    doc_map[normalized] = descriptor.doc_id
                                break
                            except Exception as exc:
                                last_error = exc
                                if attempt < retries:
                                    time.sleep(
                                        retry_backoff_seconds * (attempt + 1)
                                    )
                        else:
                            with failures_lock:
                                failures.append(
                                    (source_file, str(last_error)[:1000])
                                )
                    except Exception as exc:
                        with failures_lock:
                            failures.append((source_file, str(exc)[:1000]))
            finally:
                client.close()

        producer_thread = threading.Thread(target=producer, daemon=True)
        consumer_threads = [
            threading.Thread(
                target=consumer,
                args=(worker_id,),
                daemon=True,
            )
            for worker_id in range(enhance_workers)
        ]
        producer_thread.start()
        for thread in consumer_threads:
            thread.start()
        producer_thread.join()
        for thread in consumer_threads:
            thread.join()
    finally:
        server.stop()

    if failures:
        summary = "; ".join(
            f"{source_file}: {message}" for source_file, message in failures
        )
        raise MinerUServiceError(f"Corpus pipeline failures: {summary}")
    return doc_map


__all__ = [
    "MinerUServiceError",
    "run_corpus_pipeline",
    "run_mineru_serial",
]

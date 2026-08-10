"""Offline Ragas evaluation CLI.

Subcommands: ``preflight``, ``collect``, ``score``, ``run``.  ``collect`` and
``score`` keep separate data-access permissions; ``run`` only orchestrates the
sequence.  There is no ``--api-key`` anywhere: credentials come from the
selected process environment or an explicit ``--env-file``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import EvaluationError, load_evaluation_config, profile_manifest
from .dataset import (
    CollectedCase,
    EVALUATION_PROTOCOL_VERSION,
    RunManifest,
    load_case_inputs,
    load_corpus,
    utc_now,
)
from .evaluator_provider import PreflightError, run_preflight, static_preflight
from .gateway_client import GatewayClient
from .isolation import (
    CorpusStateError,
    IsolatedServices,
    SharedCorpus,
    backend_code_sha256,
    ensure_run_dirs,
)
from .report import publish_report

PROTOCOL_VERSION = "ragas-evaluation-protocol.v1"


def _git_revision() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            cwd=Path(__file__).resolve().parent.parent,
        )
        if result.returncode == 0:
            return result.stdout.strip()[:40]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _new_run_id() -> str:
    suffix = uuid.uuid4().hex[:8]
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"ragas-{timestamp}-{suffix}"


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _backend_settings() -> dict[str, Any]:
    """Effective backend RAG settings used to fingerprint the corpus."""
    from index_tree.config import load_settings

    return load_settings().to_dict()


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--output-root", default=".local/artifacts/ragas")
    parser.add_argument("--log-root", default=None)
    parser.add_argument("--keep-services", action="store_true")


def _add_evaluator_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default="config/ragas-evaluation.toml")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--env-file", default=None)


def _add_collect_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--corpus-root", required=True)
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--case-id-file", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--gateway-url", default=None)
    parser.add_argument("--agent-config", default="config/agent.toml")
    parser.add_argument("--agent-profile", default=None)
    parser.add_argument("--service-start-timeout", type=float, default=180.0)
    parser.add_argument("--case-timeout-seconds", type=float, default=600.0)
    parser.add_argument("--poll-interval-seconds", type=float, default=2.0)
    parser.add_argument("--no-launch-isolated", action="store_true")
    parser.add_argument("--dry-run", action="store_true")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evaluation.cli", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight")
    _add_common(preflight)
    _add_evaluator_common(preflight)
    preflight.add_argument("--evaluator-model", default=None)
    preflight.add_argument("--base-url", default=None)
    preflight.add_argument("--request-timeout-seconds", type=float, default=None)

    collect = subparsers.add_parser("collect")
    _add_common(collect)
    _add_collect_common(collect)

    score = subparsers.add_parser("score")
    _add_common(score)
    _add_evaluator_common(score)
    score.add_argument("--dataset", required=True)
    score.add_argument("--run", dest="run_id", required=True)
    score.add_argument("--only-case", default=None)
    score.add_argument("--evaluator-model", default=None)
    score.add_argument("--base-url", default=None)
    score.add_argument("--request-timeout-seconds", type=float, default=None)
    score.add_argument("--max-concurrency", type=int, default=None)
    score.add_argument("--provider-retries", type=int, default=None)
    score.add_argument("--overwrite-score", action="store_true")

    run = subparsers.add_parser("run")
    _add_common(run)
    _add_evaluator_common(run)
    _add_collect_common(run)
    run.add_argument("--only-case", default=None)
    run.add_argument("--evaluator-model", default=None)
    run.add_argument("--base-url", default=None)
    run.add_argument("--request-timeout-seconds", type=float, default=None)
    run.add_argument("--max-concurrency", type=int, default=None)
    run.add_argument("--provider-retries", type=int, default=None)
    run.add_argument("--skip-preflight", action="store_true")
    return parser.parse_args(argv)


def _run_dir_for(args: argparse.Namespace) -> Path:
    run_id = args.run_id or _new_run_id()
    return Path(args.output_root) / run_id


def _write_manifest(run_dir: Path, manifest: RunManifest) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )


def _load_manifest(run_dir: Path) -> RunManifest:
    try:
        value = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"Could not read run manifest: {exc}") from exc
    return RunManifest.model_validate(value)


def _prepare_collect_args(args: argparse.Namespace) -> tuple[Any, str, str, RunManifest, Path]:
    cases, dataset_sha256 = load_case_inputs(
        args.dataset,
        case_ids=args.case_id or None,
        case_id_file=args.case_id_file,
        limit=args.limit,
    )
    _corpus, corpus_sha256 = load_corpus(args.manifest, args.corpus_root)
    run_dir = _run_dir_for(args)
    prior_manifest: RunManifest | None = None
    if run_dir.exists() and any(run_dir.iterdir()):
        # A non-empty run directory is a resume: collector skips terminal
        # cases, but only when dataset/corpus fingerprints still match.
        manifest_path = run_dir / "run_manifest.json"
        if manifest_path.is_file():
            try:
                prior_manifest = RunManifest.model_validate(
                    json.loads(manifest_path.read_text(encoding="utf-8"))
                )
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise EvaluationError(
                    f"Existing run directory has an unreadable manifest: "
                    f"{run_dir}"
                ) from exc
            if prior_manifest.run_id != run_dir.name:
                raise EvaluationError(
                    f"Refusing to resume run directory with a mismatched "
                    f"run_id: {run_dir}"
                )
            if prior_manifest.dataset_sha256 != dataset_sha256:
                raise EvaluationError(
                    "Refusing to resume: the dataset fingerprint changed for "
                    f"{run_dir}."
                )
            if prior_manifest.corpus_sha256 != corpus_sha256:
                raise EvaluationError(
                    "Refusing to resume: the corpus fingerprint changed for "
                    f"{run_dir}."
                )
    ensure_run_dirs(args.run_id or run_dir.name)
    manifest = RunManifest(
        run_id=run_dir.name,
        protocol_version=PROTOCOL_VERSION,
        evaluation_protocol_version=EVALUATION_PROTOCOL_VERSION,
        dataset_sha256=dataset_sha256,
        corpus_sha256=corpus_sha256,
        git_revision=_git_revision(),
        timeout_seconds=args.case_timeout_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
        started_at=(
            prior_manifest.started_at if prior_manifest is not None else utc_now()
        ),
        case_filter={
            "case_ids": list(args.case_id),
            "case_id_file": args.case_id_file,
            "limit": args.limit,
            "selected_count": len(cases),
        },
    )
    return cases, dataset_sha256, corpus_sha256, manifest, run_dir


def _upload_corpus(
    corpus: SharedCorpus,
    isolation: IsolatedServices,
    args: argparse.Namespace,
) -> list[str]:
    """Upload the manifest PDFs once and record the doc map for reuse."""
    from pageindex_agent.infrastructure.pageindex_http import PageIndexHTTPClient

    from .dataset import _load_json

    manifest = _load_json(args.manifest)
    corpus_root = Path(args.corpus_root)
    client = PageIndexHTTPClient(isolation.backend_url, timeout_seconds=3600)
    entries = [
        entry
        for entry in manifest.get("corpus", [])
        if isinstance(entry, dict) and entry.get("source_file")
    ]

    def upload_one(entry: dict[str, Any]) -> tuple[str, str]:
        source_file = str(entry.get("source_file", ""))
        path = corpus_root / source_file
        descriptor = client.upload_document(
            path.name,
            path.read_bytes(),
            mode="auto",
        )
        return source_file.replace("\\", "/"), descriptor.doc_id

    try:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=len(entries) or 1) as pool:
            results = list(pool.map(upload_one, entries))
    finally:
        client.close()
    doc_map = dict(results)
    doc_ids = [
        doc_map[str(entry.get("source_file", "")).replace("\\", "/")]
        for entry in entries
    ]
    corpus.save_state(doc_map)
    return doc_ids


def _reuse_corpus(
    corpus: SharedCorpus,
    isolation: IsolatedServices,
    args: argparse.Namespace,
) -> list[str]:
    """Validate the cached corpus workspace against the live backend."""
    from pageindex_agent.infrastructure.pageindex_http import PageIndexHTTPClient

    from .dataset import _load_json

    state = corpus.load_state()
    if state is None:
        raise CorpusStateError("Shared corpus state is missing.")
    manifest = _load_json(args.manifest)
    client = PageIndexHTTPClient(isolation.backend_url, timeout_seconds=60)
    try:
        live = {item.doc_id for item in client.list_documents()}
    finally:
        client.close()
    doc_ids: list[str] = []
    for entry in manifest.get("corpus", []):
        source_file = str(entry.get("source_file", "")).replace("\\", "/")
        doc_id = state["doc_map"].get(source_file)
        if doc_id is None or doc_id not in live:
            raise CorpusStateError(
                f"Shared corpus workspace is missing document: {source_file}"
            )
        doc_ids.append(doc_id)
    return doc_ids


def _isolation_ports(
    isolation: IsolatedServices | None,
) -> dict[str, int] | None:
    if isolation is None:
        return None
    return {
        "backend": isolation.backend_port,
        "gateway": isolation.gateway_port,
    }


def _prepare_mineru_batch_cache(args: argparse.Namespace) -> None:
    """Run one persistent MinerU service serially over the corpus."""

    from .dataset import _load_json
    from .mineru_service import run_mineru_serial

    batch_out = os.environ.get("PAGEINDEX_MINERU_BATCH_ROOT", "").strip()
    if not batch_out:
        raise EvaluationError("PAGEINDEX_MINERU_BATCH_ROOT is not configured.")
    manifest = _load_json(args.manifest)
    corpus_root = Path(args.corpus_root)
    pdf_paths = [
        corpus_root / str(entry.get("source_file", ""))
        for entry in manifest.get("corpus", [])
        if isinstance(entry, dict) and entry.get("source_file")
    ]
    if not pdf_paths:
        raise EvaluationError("Corpus manifest declares no PDF files.")
    run_mineru_serial(pdf_paths, Path(batch_out).parent)


def _ensure_corpus(
    corpus: SharedCorpus,
    args: argparse.Namespace,
    manifest: RunManifest,
) -> tuple[IsolatedServices, list[str]]:
    """Start isolated services and make the shared corpus workspace ready."""
    isolation: IsolatedServices | None = None
    try:
        for attempt in range(2):
            if isolation is not None:
                isolation.close()
                isolation = None
            reuse = corpus.reusable()
            if not reuse:
                corpus.clear_workspace()
                _prepare_mineru_batch_cache(args)
            isolation = IsolatedServices(
                run_id=manifest.run_id,
                agent_config_path=args.agent_config,
                agent_active_profile=args.agent_profile,
                backend_start_timeout_seconds=args.service_start_timeout,
                keep_services=args.keep_services,
                workspace=corpus.workspace_dir,
            )
            isolation.start()
            if reuse:
                try:
                    scope_doc_ids = _reuse_corpus(corpus, isolation, args)
                except CorpusStateError as exc:
                    if attempt == 0:
                        continue
                    raise EvaluationError(
                        "Shared corpus workspace validation failed even after "
                        "rebuild."
                    ) from exc
                return isolation, scope_doc_ids
            return isolation, _upload_corpus(corpus, isolation, args)
    except Exception:
        if isolation is not None:
            isolation.close()
        raise
    raise EvaluationError("Unreachable: corpus preparation loop did not return.")


def _collect_impl(args: argparse.Namespace) -> int:
    cases, dataset_sha256, corpus_sha256, manifest, run_dir = _prepare_collect_args(args)

    if args.dry_run:
        _write_manifest(run_dir, manifest)
        print(
            json.dumps(
                {
                    "run_id": manifest.run_id,
                    "case_count": len(cases),
                    "dataset_sha256": dataset_sha256,
                    "corpus_sha256": corpus_sha256,
                    "output_root": str(run_dir),
                    "dry_run": True,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.gateway_url and not args.no_launch_isolated:
        raise EvaluationError(
            "Explicit --gateway-url requires --no-launch-isolated (external URL must never reuse default DB/workspace)."
        )

    isolation: IsolatedServices | None = None
    corpus: SharedCorpus | None = None
    scope_doc_ids: list[str] = []
    if args.no_launch_isolated:
        if not args.gateway_url:
            raise EvaluationError("--no-launch-isolated requires --gateway-url")
        gateway_url = args.gateway_url
        agent_db_path = None
    else:
        batch_base = (
            _repo_root()
            / ".local"
            / "runtime"
            / "ragas"
            / "mineru-batch"
            / corpus_sha256
        )
        os.environ["PAGEINDEX_MINERU_BATCH_ROOT"] = str(batch_base / "out")
        corpus = SharedCorpus(
            repo_root=_repo_root(),
            corpus_sha256=corpus_sha256,
            backend_code_sha256=backend_code_sha256(_repo_root()),
            backend_settings=_backend_settings(),
        )
        corpus.acquire()
        try:
            isolation, scope_doc_ids = _ensure_corpus(corpus, args, manifest)
            gateway_url = isolation.gateway_url
            agent_db_path = isolation.agent_db
            manifest.ports = {"backend": isolation.backend_port, "gateway": isolation.gateway_port}
            manifest.isolation = {
                "workspace": str(isolation.workspace),
                "agent_db": str(isolation.agent_db),
                "session_db": str(isolation.session_db),
            }
        except Exception:
            if isolation is not None:
                isolation.close()
            corpus.release(
                keep_services=args.keep_services,
                services=_isolation_ports(isolation),
            )
            raise

    _write_manifest(run_dir, manifest)
    client = GatewayClient(
        gateway_url,
        timeout_seconds=max(args.case_timeout_seconds, 60),
        poll_interval_seconds=args.poll_interval_seconds,
    )
    try:
        from .collector import collect_run

        results, counts = collect_run(
            cases,
            run_id=manifest.run_id,
            run_dir=run_dir,
            scope_doc_ids=scope_doc_ids,
            client=client,
            agent_db_path=agent_db_path,
            case_timeout_seconds=args.case_timeout_seconds,
            poll_interval_seconds=args.poll_interval_seconds,
        )
        manifest.failure_summary = counts
        manifest.finished_at = utc_now()
        _write_manifest(run_dir, manifest)
        print(
            json.dumps(
                {"run_id": manifest.run_id, "collected": counts, "run_dir": str(run_dir)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        client.close()
        if isolation is not None:
            isolation.close()
        if corpus is not None:
            corpus.release(
                keep_services=args.keep_services,
                services=_isolation_ports(isolation),
            )


def _preflight_impl(args: argparse.Namespace) -> int:
    config = load_evaluation_config(args.config)
    profile = config.profile(args.profile)
    static_preflight(profile, model=args.evaluator_model)
    result = asyncio.run(
        run_preflight(
            profile,
            env_file=args.env_file,
            model=args.evaluator_model,
            base_url=args.base_url,
            request_timeout_seconds=args.request_timeout_seconds,
        )
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _score_impl(args: argparse.Namespace) -> int:
    config = load_evaluation_config(args.config)
    profile = config.profile(args.profile)
    run_dir = Path(args.output_root) / args.run_id
    if not run_dir.is_dir():
        raise EvaluationError(f"Run directory does not exist: {run_dir}")
    manifest = _load_manifest(run_dir)
    if not Path(args.dataset).is_file():
        raise EvaluationError("score requires --dataset (the gold dataset path)")
    from .scorer import score_run

    max_concurrency = (
        args.max_concurrency
        if args.max_concurrency is not None
        else profile.runtime.max_concurrency
    )
    provider_retries = (
        args.provider_retries
        if args.provider_retries is not None
        else profile.runtime.provider_retries
    )
    print(
        f"[score] start run_id={args.run_id} "
        f"max_concurrency={max_concurrency or 'all'} "
        f"provider_retries={provider_retries} "
        f"request_timeout={args.request_timeout_seconds or profile.runtime.request_timeout_seconds}",
        file=sys.stderr,
        flush=True,
    )
    scored, counts, fingerprint = score_run(
        run_dir=run_dir,
        gold_path=args.dataset,
        profile=profile,
        env_file=args.env_file,
        model=args.evaluator_model,
        base_url=args.base_url,
        request_timeout_seconds=args.request_timeout_seconds,
        max_concurrency=max_concurrency,
        provider_retries=provider_retries,
        only_case=args.only_case,
        overwrite=getattr(args, "overwrite_score", False),
    )
    manifest.judge_profile = profile_manifest(profile, profile_name=config.active_profile)
    manifest.judge_profile["model"] = args.evaluator_model or profile.model
    if getattr(args, "overwrite_score", False):
        # v2 refusal semantics are only materialized by an explicit re-score.
        manifest.evaluation_protocol_version = EVALUATION_PROTOCOL_VERSION
    cases = _load_cases_for_report(run_dir)
    publish_report(run_dir=run_dir, manifest=manifest, cases=cases, scores=scored)
    manifest.finished_at = utc_now()
    _write_manifest(run_dir, manifest)
    print(
        json.dumps(
            {
                "run_id": manifest.run_id,
                "score_counts": counts,
                "fingerprint": fingerprint,
                "run_dir": str(run_dir),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_cases_for_report(run_dir: Path) -> list[CollectedCase]:
    from .scorer import _load_cases

    return list(_load_cases(run_dir / "cases.jsonl").values())


def _run_impl(args: argparse.Namespace) -> int:
    # Combined run: preflight (unless skipped) -> collect -> score.
    if not args.run_id:
        args.run_id = _new_run_id()
    if args.dry_run:
        # Dry-run is a pure local validation; it never starts services or
        # calls the evaluator, so it must not require a credential.
        return _collect_impl(args)
    if not args.skip_preflight:
        config = load_evaluation_config(args.config)
        profile = config.profile(args.profile)
        static_preflight(profile, model=args.evaluator_model)
        result = asyncio.run(
            run_preflight(
                profile,
                env_file=args.env_file,
                model=args.evaluator_model,
                base_url=args.base_url,
                request_timeout_seconds=args.request_timeout_seconds,
            )
        )
        print(json.dumps({"preflight": result}, ensure_ascii=False))
    _collect_impl(args)
    return _score_impl(args)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.command == "preflight":
            return _preflight_impl(args)
        if args.command == "collect":
            return _collect_impl(args)
        if args.command == "score":
            return _score_impl(args)
        if args.command == "run":
            return _run_impl(args)
    except (EvaluationError, PreflightError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["EVALUATION_PROTOCOL_VERSION", "PROTOCOL_VERSION", "main"]

"""Command-line entry point for question-reference rewrite runs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from pageindex_agent.config import load_agent_config

from .dataset import (
    build_question_reference_inputs,
    dry_run_summary,
    load_dataset,
    load_manifest,
)
from .prompts import PROMPT_VERSION, prompt_hashes
from .provider import load_question_reference_provider
from .publish import publish
from .workflow import QuestionReferenceWorkflow, WorkflowError


DEFAULT_OUTPUT_ROOT = ".local/agent-runs/question-reference-rewrite"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--profile", default="opencode-deepseek-v4-flash")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--output-root", type=Path, default=Path(DEFAULT_OUTPUT_ROOT))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--run-dir", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("preflight", help="validate config, hashes, and one structured request")
    run = sub.add_parser("run", help="run pending cases, concurrently by default")
    run.add_argument("--case-ids", default="")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--retry-unresolved", action="store_true")
    run.add_argument("--workers", type=int, default=0, help="0 runs all selected cases concurrently")

    sub.add_parser("status", help="summarize a run")
    publish_parser = sub.add_parser("publish", help="publish v1.1.0 without model calls")
    publish_parser.add_argument("--archive-dir", type=Path, default=None)
    publish_parser.add_argument("--readme", type=Path, default=None)
    return parser


def _resolve_run_dir(args: argparse.Namespace) -> Path:
    if args.run_dir is not None:
        if not args.run_id:
            args.run_id = args.run_dir.name
        return args.run_dir
    if args.run_id:
        return Path(args.output_root) / args.run_id
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"qr-{timestamp}"
    args.run_id = run_id
    return Path(args.output_root) / run_id


def _load_inputs(args: argparse.Namespace):
    dataset, dataset_sha256 = load_dataset(args.dataset)
    manifest, manifest_sha256 = load_manifest(args.manifest)
    inputs = build_question_reference_inputs(dataset, manifest)
    return dataset, manifest, inputs, dataset_sha256, manifest_sha256


def _new_workflow(args: argparse.Namespace, run_dir: Path):
    dataset, manifest, inputs, dataset_sha256, manifest_sha256 = _load_inputs(args)
    provider, snapshot = load_question_reference_provider(
        args.config,
        profile_name=args.profile,
    )
    return QuestionReferenceWorkflow(
        run_id=args.run_id,
        run_dir=run_dir,
        provider=provider,
        dataset=dataset,
        manifest=manifest,
        inputs=inputs,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        profile_name=args.profile,
        profile=provider.profile,
        prompt_version=PROMPT_VERSION,
        prompt_hashes=prompt_hashes(),
    )


def _preflight(args: argparse.Namespace) -> int:
    dataset, manifest, inputs, dataset_sha256, manifest_sha256 = _load_inputs(args)
    provider, snapshot = load_question_reference_provider(
        args.config,
        profile_name=args.profile,
    )
    workflow = QuestionReferenceWorkflow(
        run_id="preflight",
        run_dir=Path(".local/scratch/question-reference-preflight"),
        provider=provider,
        dataset=dataset,
        manifest=manifest,
        inputs=inputs,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        profile_name=args.profile,
        profile=provider.profile,
        prompt_version=PROMPT_VERSION,
        prompt_hashes=prompt_hashes(),
    )
    result = workflow.preflight()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _run(args: argparse.Namespace) -> int:
    dataset, manifest, inputs, dataset_sha256, manifest_sha256 = _load_inputs(args)
    if args.dry_run:
        summary = dry_run_summary(dataset, manifest, inputs)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    run_dir = _resolve_run_dir(args)
    provider, snapshot = load_question_reference_provider(
        args.config,
        profile_name=args.profile,
    )
    workflow = QuestionReferenceWorkflow(
        run_id=args.run_id,
        run_dir=run_dir,
        provider=provider,
        dataset=dataset,
        manifest=manifest,
        inputs=inputs,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        profile_name=args.profile,
        profile=provider.profile,
        prompt_version=PROMPT_VERSION,
        prompt_hashes=prompt_hashes(),
    )
    if not workflow.store.manifest_path.exists():
        workflow.ensure_new_run()
    case_ids = [item.strip() for item in args.case_ids.split(",") if item.strip()] if args.case_ids else None
    result = workflow.run(
        case_ids=case_ids,
        retry_unresolved=args.retry_unresolved,
        workers=args.workers,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _status(args: argparse.Namespace) -> int:
    run_dir = _resolve_run_dir(args)
    config = load_agent_config(args.config)
    profile = config.profile(args.profile)
    dataset, manifest, inputs, dataset_sha256, manifest_sha256 = _load_inputs(args)
    workflow = QuestionReferenceWorkflow(
        run_id=args.run_id or run_dir.name,
        run_dir=run_dir,
        provider=None,
        dataset=dataset,
        manifest=manifest,
        inputs=inputs,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        profile_name=args.profile,
        profile=profile,
        prompt_version=PROMPT_VERSION,
        prompt_hashes=prompt_hashes(),
    )
    print(json.dumps(workflow.status(), ensure_ascii=False, indent=2))
    return 0


def _publish(args: argparse.Namespace) -> int:
    run_dir = _resolve_run_dir(args)
    result = publish(
        run_dir,
        args.dataset,
        args.manifest,
        archive_dir=args.archive_dir,
        readme_path=args.readme,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "preflight":
            return _preflight(args)
        if args.command == "run":
            return _run(args)
        if args.command == "status":
            return _status(args)
        if args.command == "publish":
            return _publish(args)
    except (WorkflowError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

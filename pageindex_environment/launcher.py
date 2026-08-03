"""Run the new backend or Agent with an isolated selected environment."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import os
from pathlib import Path
import subprocess
import sys

from . import ENV_FILE_VARIABLE, load_dotenv_file


_SECRET_NAMES = {"OPENAI_API_KEY", "DEEPSEEK_API_KEY", "HF_TOKEN"}


def _is_project_variable(name: str) -> bool:
    return (
        name.startswith("PAGEINDEX_")
        or name.startswith("MINERU_")
        or name in _SECRET_NAMES
        or name in {"OPENAI_API_BASE", "OPENAI_BASE_URL"}
    )


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def build_isolated_environment(
    env_file: str | os.PathLike[str],
    *,
    inherited: Mapping[str, str] | None = None,
    repo_root: str | os.PathLike[str] | None = None,
) -> dict[str, str]:
    """Build a child environment without project-level inherited conflicts."""

    root = Path(repo_root).resolve() if repo_root is not None else _repo_root()
    selected_path = Path(env_file).expanduser()
    if not selected_path.is_absolute():
        selected_path = root / selected_path
    selected_path = selected_path.resolve(strict=False)
    selected = load_dotenv_file(selected_path)
    selected.pop(ENV_FILE_VARIABLE, None)

    source = dict(os.environ if inherited is None else inherited)
    child = {
        key: value for key, value in source.items() if not _is_project_variable(key)
    }
    child.update(selected)
    child[ENV_FILE_VARIABLE] = str(selected_path)
    return child


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop one launched service and all of its descendants."""

    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run(command: list[str], *, env_file: str, repo_root: Path) -> int:
    environment = build_isolated_environment(
        env_file,
        repo_root=repo_root,
    )
    process = subprocess.Popen(command, cwd=repo_root, env=environment)
    try:
        return process.wait()
    except KeyboardInterrupt:
        _terminate_process_tree(process)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="target", required=True)

    for target in ("backend", "agent"):
        subparser = subparsers.add_parser(target)
        subparser.add_argument(
            "--env-file",
            default=".env.local",
            help="Selected local environment file for the isolated process.",
        )
        subparser.add_argument("--repo-root", type=Path, default=None)
        if target == "backend":
            subparser.add_argument("--host", default="127.0.0.1")
            subparser.add_argument("--port", type=int, default=8000)
        else:
            subparser.add_argument("--address", default="127.0.0.1")
            subparser.add_argument("--port", type=int, default=8501)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = (args.repo_root or _repo_root()).resolve()
    if args.target == "backend":
        command = [
            sys.executable,
            "-m",
            "uvicorn",
            "index_tree.api.app:create_app",
            "--factory",
            "--host",
            args.host,
            "--port",
            str(args.port),
        ]
    else:
        command = [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            "pageindex_agent/streamlit_app.py",
            "--server.address",
            args.address,
            "--server.port",
            str(args.port),
        ]
    return _run(command, env_file=args.env_file, repo_root=root)


if __name__ == "__main__":
    raise SystemExit(main())

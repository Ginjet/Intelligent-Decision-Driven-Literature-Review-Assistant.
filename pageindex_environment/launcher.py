"""Run the new backend or Agent with an isolated selected environment."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import ENV_FILE_VARIABLE, load_dotenv_file


_SECRET_NAMES = {"OPENAI_API_KEY", "DEEPSEEK_API_KEY", "HF_TOKEN"}
_LAUNCHER_PASSTHROUGH_NAMES = {"PAGEINDEX_AGENT_FRONTEND_DIR"}
_DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
_OLLAMA_HEALTH_TIMEOUT_SECONDS = 2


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
    # The workspace launcher owns this local build path; it is not Agent model
    # configuration and must survive the selected-environment isolation.
    for name in _LAUNCHER_PASSTHROUGH_NAMES:
        if value := source.get(name):
            child[name] = value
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


def _ollama_endpoint(environment: Mapping[str, str]) -> str:
    return (
        environment.get("PAGEINDEX_EMBEDDING_ENDPOINT", "").strip()
        or environment.get("PAGEINDEX_OLLAMA_BASE_URL", "").strip()
        or _DEFAULT_OLLAMA_BASE_URL
    ).rstrip("/")


def _ollama_enabled(environment: Mapping[str, str]) -> bool:
    provider = environment.get("PAGEINDEX_EMBEDDING_PROVIDER", "ollama")
    return provider.strip().casefold() not in {"none", "disabled", "off", "false", "0"}


def _local_ollama_target(endpoint: str) -> tuple[str, int] | None:
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
        port = parsed.port or 11434
    except ValueError:
        return None
    if parsed.scheme != "http" or hostname not in {"127.0.0.1", "localhost", "::1"}:
        return None
    return hostname, port


def _ollama_ready(endpoint: str) -> bool:
    try:
        request = Request(f"{endpoint}/api/tags", method="GET")
        with urlopen(request, timeout=_OLLAMA_HEALTH_TIMEOUT_SECONDS) as response:
            return 200 <= response.status < 300
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return False


def _start_ollama(
    endpoint: str,
    target: tuple[str, int],
    *,
    environment: Mapping[str, str],
    repo_root: Path,
    timeout_seconds: float,
) -> subprocess.Popen[bytes]:
    executable = shutil.which("ollama")
    if executable is None:
        raise RuntimeError(
            "Ollama is not running and the 'ollama' executable was not found on PATH."
        )

    log_root = repo_root / ".local" / "runtime" / "ollama"
    log_root.mkdir(parents=True, exist_ok=True)
    log_path = log_root / "serve.log"
    host, port = target
    host_value = f"[{host}]" if ":" in host else host
    child_environment = dict(environment)
    child_environment["OLLAMA_HOST"] = f"{host_value}:{port}"
    popen_options: dict[str, object] = {
        "cwd": repo_root,
        "env": child_environment,
        "stdin": subprocess.DEVNULL,
        "stdout": None,
        "stderr": subprocess.STDOUT,
    }
    if os.name == "nt":
        popen_options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        popen_options["start_new_session"] = True

    with log_path.open("ab") as log_file:
        popen_options["stdout"] = log_file
        process = subprocess.Popen([executable, "serve"], **popen_options)

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if _ollama_ready(endpoint):
            print(f"Started Ollama at {endpoint}; log: {log_path}")
            return process
        if process.poll() is not None:
            raise RuntimeError(
                f"Ollama exited before becoming ready. See {log_path} for details."
            )
        time.sleep(0.5)

    _terminate_process_tree(process)
    raise RuntimeError(
        f"Timed out waiting for Ollama at {endpoint}. See {log_path} for details."
    )


def _ensure_ollama(
    environment: Mapping[str, str],
    *,
    repo_root: Path,
    timeout_seconds: float = 60,
) -> subprocess.Popen[bytes] | None:
    if not _ollama_enabled(environment):
        print("Ollama auto-start skipped because embedding is disabled.")
        return None

    endpoint = _ollama_endpoint(environment)
    if _ollama_ready(endpoint):
        print(f"Ollama is already available at {endpoint}.")
        return None

    target = _local_ollama_target(endpoint)
    if target is None:
        print(f"Ollama auto-start skipped for non-local endpoint {endpoint}.")
        return None
    return _start_ollama(
        endpoint,
        target,
        environment=environment,
        repo_root=repo_root,
        timeout_seconds=timeout_seconds,
    )


def _run(
    command: list[str],
    *,
    env_file: str,
    repo_root: Path,
    auto_start_ollama: bool = False,
) -> int:
    environment = build_isolated_environment(
        env_file,
        repo_root=repo_root,
    )
    if auto_start_ollama:
        _ensure_ollama(environment, repo_root=repo_root)
    process = subprocess.Popen(command, cwd=repo_root, env=environment)
    try:
        return process.wait()
    except KeyboardInterrupt:
        _terminate_process_tree(process)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="target", required=True)

    for target in ("backend", "agent", "workspace"):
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
            subparser.add_argument(
                "--no-auto-start-ollama",
                action="store_true",
                help="Do not start local Ollama when it is unavailable.",
            )
        elif target == "agent":
            subparser.add_argument("--address", default="127.0.0.1")
            subparser.add_argument("--port", type=int, default=8501)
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
    elif args.target == "agent":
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
    else:
        command = [
            sys.executable,
            "-m",
            "uvicorn",
            "pageindex_agent.gateway.app:create_app",
            "--factory",
            "--host",
            args.address,
            "--port",
            str(args.port),
        ]
    return _run(
        command,
        env_file=args.env_file,
        repo_root=root,
        auto_start_ollama=args.target == "backend"
        and not getattr(args, "no_auto_start_ollama", False),
    )


if __name__ == "__main__":
    raise SystemExit(main())

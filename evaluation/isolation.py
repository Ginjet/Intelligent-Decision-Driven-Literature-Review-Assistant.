"""Isolated subprocess orchestration for a Ragas evaluation run.

Creates one run-specific PageIndex workspace, Agent SQLite, session DB, and
service ports under ``.local/scratch/ragas/<run_id>/``, launches the PageIndex
backend and the Agent Gateway as subprocesses with a run-specific Agent TOML,
and guarantees cleanup on exit.  Evaluation provider TOML/env is never injected
into the Agent subprocess.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class IsolationError(RuntimeError):
    pass


# The PageIndex backend has no /health route.  The Agent Gateway's own health
# check treats the backend as ready when GET /agent/documents succeeds, so the
# isolation probe uses the same catalog endpoint on the fresh empty workspace.
BACKEND_READY_PATH = "/agent/documents"


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def find_free_port(*, host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def backend_ready_url(base_url: str) -> str:
    return base_url.rstrip("/") + BACKEND_READY_PATH


def _health_ready(url: str, *, timeout_seconds: float, poll_interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(Request(url, method="GET"), timeout=2) as response:
                if 200 <= response.status < 300:
                    return True
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass
        time.sleep(poll_interval)
    return False


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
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


def ensure_run_dirs(run_id: str, *, repo_root: str | Path | None = None) -> dict[str, Path]:
    """Create and return the artifact/runtime/scratch layout for one run."""
    root = Path(repo_root or _repo_root())
    artifacts = root / ".local" / "artifacts" / "ragas" / run_id
    runtime = root / ".local" / "runtime" / "ragas" / run_id
    scratch = root / ".local" / "scratch" / "ragas" / run_id
    for path in (artifacts, runtime, scratch):
        path.mkdir(parents=True, exist_ok=True)
    return {"artifacts": artifacts, "runtime": runtime, "scratch": scratch}


def _resolve_danger_paths(workspace: Path, agent_db: Path, session_db: Path, repo_root: Path) -> None:
    """Reject reusing default production workspace/db/session paths."""
    defaults = [
        repo_root / "workspace",
        repo_root / ".local" / "runtime" / "agent" / "agent.db",
        repo_root / ".local" / "runtime" / "sessions.sqlite3",
    ]
    for value, label in (
        (workspace.resolve(), "workspace"),
        (agent_db.resolve(), "agent database"),
        (session_db.resolve(), "session database"),
    ):
        if value in [item.resolve() for item in defaults]:
            raise IsolationError(
                f"Evaluation isolation refused to reuse the default {label}: {value}"
            )


def generate_agent_toml(
    agent_config_path: str | Path,
    *,
    sqlite_path: str | Path,
    pageindex_base_url: str,
    active_profile: str | None = None,
) -> dict[str, Any]:
    """Read config/agent.toml and override only storage + pageindex base URL."""
    source = Path(agent_config_path)
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise IsolationError(f"Could not read Agent TOML: {source}") from exc
    if not isinstance(raw, Mapping):
        raise IsolationError("Agent TOML must contain a table")
    storage = dict(raw.get("storage", {}))
    storage["sqlite_path"] = str(sqlite_path)
    pageindex = dict(raw.get("pageindex", {}))
    pageindex["base_url"] = str(pageindex_base_url).rstrip("/")
    data = dict(raw)
    data["storage"] = storage
    data["pageindex"] = pageindex
    if active_profile:
        if active_profile not in data.get("profiles", {}):
            raise IsolationError(f"Unknown Agent profile for isolation: {active_profile}")
        data["active_profile"] = active_profile
    return data


def _write_toml(path: Path, data: Mapping[str, Any]) -> None:
    lines = [
        f"active_profile = {_toml_str(data.get('active_profile', ''))}",
        "",
        "[pageindex]",
        f"base_url = {_toml_str(dict(data.get('pageindex', {})).get('base_url', ''))}",
        f"timeout_seconds = {dict(data.get('pageindex', {})).get('timeout_seconds', 300)}",
        "",
        "[storage]",
        f"sqlite_path = {_toml_str(dict(data.get('storage', {})).get('sqlite_path', ''))}",
        "",
        "[runtime]",
    ]
    runtime = dict(data.get("runtime", {}))
    for key, value in runtime.items():
        if isinstance(value, bool):
            lines.append(f"{key} = {'true' if value else 'false'}")
        elif isinstance(value, (int, float)):
            lines.append(f"{key} = {value}")
        else:
            lines.append(f"{key} = {_toml_str(str(value))}")
    for name, profile in dict(data.get("profiles", {})).items():
        lines.append("")
        lines.append(f"[profiles.{name}]")
        for key, value in profile.items():
            if isinstance(value, bool):
                lines.append(f"{key} = {'true' if value else 'false'}")
            elif isinstance(value, (int, float)):
                lines.append(f"{key} = {value}")
            else:
                lines.append(f"{key} = {_toml_str(str(value))}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class IsolatedServices:
    """Context manager that launches and cleans up both services."""

    def __init__(
        self,
        *,
        run_id: str,
        repo_root: str | Path | None = None,
        agent_config_path: str | Path | None = None,
        agent_active_profile: str | None = None,
        backend_start_timeout_seconds: float = 180,
        gateway_start_timeout_seconds: float = 60,
        keep_services: bool = False,
        poll_interval: float = 0.5,
    ):
        self.run_id = run_id
        self.repo_root = Path(repo_root or _repo_root()).resolve()
        self.agent_config_path = Path(agent_config_path or "config/agent.toml")
        self.agent_active_profile = agent_active_profile
        self.backend_start_timeout_seconds = backend_start_timeout_seconds
        self.gateway_start_timeout_seconds = gateway_start_timeout_seconds
        self.keep_services = keep_services
        self.poll_interval = poll_interval
        self.dirs = ensure_run_dirs(run_id, repo_root=self.repo_root)
        self.backend_port = find_free_port()
        self.gateway_port = find_free_port()
        self.backend_url = f"http://127.0.0.1:{self.backend_port}"
        self.gateway_url = f"http://127.0.0.1:{self.gateway_port}"
        self.workspace = self.dirs["scratch"] / "workspace"
        self.agent_db = self.dirs["scratch"] / "agent.db"
        self.session_db = self.dirs["scratch"] / "sessions.sqlite3"
        self.agent_config_path_run = self.dirs["scratch"] / "agent.toml"
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._pid_registry_path = self.dirs["runtime"] / "pid_registry.json"

    def _log_path(self, name: str) -> Path:
        path = self.dirs["runtime"] / f"{name}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _write_agent_config(self) -> None:
        _resolve_danger_paths(self.workspace, self.agent_db, self.session_db, self.repo_root)
        data = generate_agent_toml(
            self.agent_config_path,
            sqlite_path=self.agent_db,
            pageindex_base_url=self.backend_url,
            active_profile=self.agent_active_profile,
        )
        _write_toml(self.agent_config_path_run, data)

    def _backend_environment(self, base_environment: Mapping[str, str]) -> dict[str, str]:
        env = dict(base_environment)
        env["PAGEINDEX_WORKSPACE"] = str(self.workspace)
        env["PAGEINDEX_SESSION_DB"] = str(self.session_db)
        env["PAGEINDEX_DEBUG_SESSIONS"] = "false"
        return env

    def _agent_environment(self, base_environment: Mapping[str, str]) -> dict[str, str]:
        env = dict(base_environment)
        env["PAGEINDEX_WORKSPACE"] = str(self.workspace)
        env["PAGEINDEX_SESSION_DB"] = str(self.session_db)
        env["PAGEINDEX_AGENT_CONFIG"] = str(self.agent_config_path_run)
        env["PAGEINDEX_API_BASE_URL"] = self.backend_url
        # Evaluation provider keys are deliberately NOT injected.
        for key in ("OPENCODE_GO_API_KEY", "OPENAI_EVAL_API_KEY"):
            env.pop(key, None)
        return env

    def _launch(self, name: str, command: Sequence[str], env: Mapping[str, str]) -> subprocess.Popen[bytes]:
        log_path = self._log_path(name)
        with log_path.open("ab") as log_file:
            popen_options: dict[str, object] = {
                "cwd": self.repo_root,
                "env": dict(env),
                "stdin": subprocess.DEVNULL,
                "stdout": log_file,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt":
                popen_options["creationflags"] = subprocess.CREATE_NO_WINDOW
            else:
                popen_options["start_new_session"] = True
            process = subprocess.Popen(list(command), **popen_options)
        self._processes[name] = process
        return process

    def start(self) -> "IsolatedServices":
        self._write_agent_config()
        base_environment = dict(os.environ)
        self._launch(
            "backend",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "index_tree.api.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.backend_port),
            ],
            self._backend_environment(base_environment),
        )
        if not _health_ready(
            backend_ready_url(self.backend_url),
            timeout_seconds=self.backend_start_timeout_seconds,
            poll_interval=self.poll_interval,
        ):
            self.close()
            raise IsolationError(
                f"PageIndex backend did not become ready at {self.backend_url} "
                f"(log: {self._log_path('backend')})"
            )
        self._launch(
            "gateway",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "pageindex_agent.gateway.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.gateway_port),
            ],
            self._agent_environment(base_environment),
        )
        if not _health_ready(
            f"{self.gateway_url}/health",
            timeout_seconds=self.gateway_start_timeout_seconds,
            poll_interval=self.poll_interval,
        ):
            self.close()
            raise IsolationError(
                f"Agent Gateway did not become ready at {self.gateway_url} "
                f"(log: {self._log_path('gateway')})"
            )
        self._write_pid_registry()
        return self

    def _write_pid_registry(self) -> None:
        registry = {
            "run_id": self.run_id,
            "ports": {
                "backend": self.backend_port,
                "gateway": self.gateway_port,
            },
            "processes": {
                name: {"pid": process.pid, "name": name}
                for name, process in self._processes.items()
            },
        }
        self._pid_registry_path.write_text(
            __import__("json").dumps(registry, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def stop(self) -> None:
        for name in ("gateway", "backend"):
            process = self._processes.get(name)
            if process is not None:
                _terminate_process_tree(process)
        self._processes.clear()

    def close(self) -> None:
        if not self.keep_services:
            self.stop()

    def __enter__(self) -> "IsolatedServices":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


__all__ = [
    "IsolatedServices",
    "IsolationError",
    "ensure_run_dirs",
    "find_free_port",
    "generate_agent_toml",
]

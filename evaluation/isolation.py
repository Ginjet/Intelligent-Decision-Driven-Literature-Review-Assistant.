"""Isolated subprocess orchestration for a Ragas evaluation run.

Creates one run-specific PageIndex workspace, Agent SQLite, session DB, and
service ports under ``.local/scratch/ragas/<run_id>/``, launches the PageIndex
backend and the Agent Gateway as subprocesses with a run-specific Agent TOML,
and guarantees cleanup on exit.  Evaluation provider TOML/env is never injected
into the Agent subprocess.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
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


def ensure_run_dirs(
    run_id: str,
    *,
    repo_root: str | Path | None = None,
    namespace: str = "ragas",
) -> dict[str, Path]:
    """Create and return the artifact/runtime/scratch layout for one run."""
    root = Path(repo_root or _repo_root())
    artifacts = root / ".local" / "artifacts" / namespace / run_id
    runtime = root / ".local" / "runtime" / namespace / run_id
    scratch = root / ".local" / "scratch" / namespace / run_id
    for path in (artifacts, runtime, scratch):
        path.mkdir(parents=True, exist_ok=True)
    return {"artifacts": artifacts, "runtime": runtime, "scratch": scratch}


CORPUS_WORKSPACE_RELATIVE = Path(".local") / "runtime" / "ragas" / "corpus-workspace"
CORPUS_STATE_RELATIVE = Path(".local") / "runtime" / "ragas" / "corpus-state.json"
CORPUS_LOCK_RELATIVE = Path(".local") / "runtime" / "ragas" / "corpus.lock"

# Backend source/data files that determine the parsed/indexed corpus.  JSON is
# included because the flash parser ships dictionaries/tables as data assets.
BACKEND_CODE_SUFFIXES = frozenset({".py", ".json"})


class CorpusStateError(RuntimeError):
    """Raised when a shared corpus workspace cannot be validated for reuse."""


def backend_code_sha256(repo_root: str | Path) -> str:
    """Hash the backend source that determines parsed/indexed corpus output.

    Scoped to ``index_tree/`` (parser, search, page rendering, and the flash
    data assets) so evaluation-only or Agent-only commits do not invalidate
    the shared corpus workspace.  Bytecode caches are excluded.
    """
    root = Path(repo_root).resolve() / "index_tree"
    hasher = hashlib.sha256()
    try:
        files = sorted(
            path
            for path in root.rglob("*")
            if path.is_file()
            and path.suffix.lower() in BACKEND_CODE_SUFFIXES
            and "__pycache__" not in path.parts
        )
    except OSError as exc:
        raise IsolationError(
            f"Could not scan backend source for corpus fingerprint: {exc}"
        ) from exc
    for path in files:
        rel = path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest()


def corpus_fingerprint(
    *,
    corpus_sha256: str,
    backend_code_sha256: str,
    backend_settings: Mapping[str, Any],
) -> str:
    """Fingerprint everything that determines the parsed/indexed corpus.

    Corpus content, backend parsing/indexing code, and backend RAG settings
    all change what the workspace contains.  The Git revision is deliberately
    not included so evaluation-only commits stop forcing a full rebuild.
    """
    payload = {
        "corpus_sha256": corpus_sha256,
        "backend_code_sha256": backend_code_sha256,
        "backend_settings": {
            str(key): str(value) for key, value in sorted(backend_settings.items())
        },
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _url_ready(url: str, *, timeout_seconds: float = 2.0) -> bool:
    try:
        with urlopen(Request(url, method="GET"), timeout=timeout_seconds) as response:
            return 200 <= response.status < 300
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return False


class SharedCorpus:
    """One reusable corpus workspace shared by all evaluation runs.

    The corpus (source PDFs and their parsed/indexed artifacts) is expensive to
    build, so it lives at ``.local/runtime/ragas/corpus-workspace`` and is
    reused across runs as long as the corpus, backend code, and backend RAG
    settings are unchanged.  A marker file serializes concurrent runs, and
    services kept alive with ``--keep-services`` are remembered so a later run
    refuses to start a second backend on the same workspace.
    """

    def __init__(
        self,
        *,
        repo_root: str | Path,
        corpus_sha256: str,
        backend_code_sha256: str,
        backend_settings: Mapping[str, Any],
    ) -> None:
        root = Path(repo_root).resolve()
        self.workspace_dir = root / CORPUS_WORKSPACE_RELATIVE
        self.state_path = root / CORPUS_STATE_RELATIVE
        self.lock_path = root / CORPUS_LOCK_RELATIVE
        self.fingerprint = corpus_fingerprint(
            corpus_sha256=corpus_sha256,
            backend_code_sha256=backend_code_sha256,
            backend_settings=backend_settings,
        )

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                self._raise_if_busy()
                try:
                    self.lock_path.unlink()
                except FileNotFoundError:
                    pass
                continue
            except OSError as exc:
                raise IsolationError(
                    f"Could not create corpus lock: {exc}"
                ) from exc
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump({"pid": os.getpid(), "services": None}, stream)
            except OSError as exc:
                self.lock_path.unlink(missing_ok=True)
                raise IsolationError(
                    f"Could not write corpus lock: {exc}"
                ) from exc
            return
        raise IsolationError(
            "Could not acquire the shared corpus workspace lock."
        )

    def _raise_if_busy(self) -> None:
        try:
            marker = json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return
        if not isinstance(marker, Mapping):
            return
        pid = marker.get("pid")
        if isinstance(pid, int) and pid > 0 and _pid_alive(pid):
            raise IsolationError(
                "Shared corpus workspace is in use by another evaluation run "
                f"(pid {pid}). Wait for it to finish before retrying."
            )
        services = marker.get("services")
        if isinstance(services, Mapping):
            backend_port = services.get("backend")
            gateway_port = services.get("gateway")
            if (
                isinstance(backend_port, int)
                and isinstance(gateway_port, int)
                and (
                    _url_ready(
                        f"http://127.0.0.1:{backend_port}/agent/documents"
                    )
                    or _url_ready(f"http://127.0.0.1:{gateway_port}/health")
                )
            ):
                raise IsolationError(
                    "Previous evaluation kept its services running "
                    "(--keep-services). Stop them, or reuse them with "
                    "--no-launch-isolated --gateway-url."
                )

    def release(
        self,
        *,
        keep_services: bool = False,
        services: Mapping[str, int] | None = None,
    ) -> None:
        try:
            marker = json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return
        if not isinstance(marker, Mapping) or marker.get("pid") != os.getpid():
            return
        if keep_services and services:
            payload = dict(marker)
            payload["services"] = {
                "backend": int(services["backend"]),
                "gateway": int(services["gateway"]),
            }
            self.lock_path.write_text(
                json.dumps(payload, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            return
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass

    def save_state(self, doc_map: Mapping[str, str]) -> None:
        payload = {
            "fingerprint": self.fingerprint,
            "doc_map": {str(key): str(value) for key, value in doc_map.items()},
        }
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def load_state(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(value, Mapping):
            return None
        doc_map = value.get("doc_map")
        if not isinstance(doc_map, Mapping):
            return None
        return {
            "fingerprint": str(value.get("fingerprint", "")),
            "doc_map": {
                str(key): str(item) for key, item in doc_map.items()
            },
        }

    def reusable(self) -> bool:
        """True when the cached workspace matches the current fingerprint."""
        state = self.load_state()
        if state is None or state.get("fingerprint") != self.fingerprint:
            return False
        if not state.get("doc_map"):
            return False
        return (self.workspace_dir / "workspace.json").is_file()

    def clear_workspace(self) -> None:
        """Wipe the dedicated corpus workspace so it can be rebuilt."""
        ragas_root = self.lock_path.parent.resolve()
        target = self.workspace_dir.resolve()
        if not target.is_relative_to(ragas_root):
            raise IsolationError(
                f"Refusing to clear a non-evaluation workspace: "
                f"{self.workspace_dir}"
            )
        target.mkdir(parents=True, exist_ok=True)
        for item in list(target.iterdir()):
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()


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


def _toml_key(value: str) -> str:
    """Return a safe TOML key: bare when possible, quoted otherwise.

    TOML bare keys may only contain A-Za-z0-9_-; keys with dots (for example
    ``gpt-5.6-sol``) must be quoted or they are parsed as nested tables.
    """
    if value and all(c.isalnum() or c in "_-" for c in value):
        return value
    return _toml_str(value)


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
            lines.append(f"{_toml_key(key)} = {'true' if value else 'false'}")
        elif isinstance(value, (int, float)):
            lines.append(f"{_toml_key(key)} = {value}")
        else:
            lines.append(f"{_toml_key(key)} = {_toml_str(str(value))}")
    for name, profile in dict(data.get("profiles", {})).items():
        lines.append("")
        lines.append(f"[profiles.{_toml_key(name)}]")
        for key, value in profile.items():
            if isinstance(value, bool):
                lines.append(f"{_toml_key(key)} = {'true' if value else 'false'}")
            elif isinstance(value, (int, float)):
                lines.append(f"{_toml_key(key)} = {value}")
            else:
                lines.append(f"{_toml_key(key)} = {_toml_str(str(value))}")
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
        namespace: str = "ragas",
        agent_config_path: str | Path | None = None,
        agent_active_profile: str | None = None,
        backend_start_timeout_seconds: float = 180,
        gateway_start_timeout_seconds: float = 60,
        keep_services: bool = False,
        poll_interval: float = 0.5,
        workspace: str | Path | None = None,
        frontend_root: str | Path | None = None,
        debug_sessions: bool = False,
    ):
        self.run_id = run_id
        self.namespace = namespace
        self.repo_root = Path(repo_root or _repo_root()).resolve()
        self.agent_config_path = Path(agent_config_path or "config/agent.toml")
        self.agent_active_profile = agent_active_profile
        self.backend_start_timeout_seconds = backend_start_timeout_seconds
        self.gateway_start_timeout_seconds = gateway_start_timeout_seconds
        self.keep_services = keep_services
        self.poll_interval = poll_interval
        self.dirs = ensure_run_dirs(
            run_id,
            repo_root=self.repo_root,
            namespace=namespace,
        )
        self.backend_port = find_free_port()
        self.gateway_port = find_free_port()
        self.backend_url = f"http://127.0.0.1:{self.backend_port}"
        self.gateway_url = f"http://127.0.0.1:{self.gateway_port}"
        self.workspace = (
            Path(workspace) if workspace is not None else self.dirs["scratch"] / "workspace"
        )
        self.agent_db = self.dirs["scratch"] / "agent.db"
        self.session_db = self.dirs["scratch"] / "sessions.sqlite3"
        self.agent_config_path_run = self.dirs["scratch"] / "agent.toml"
        self.frontend_root = (
            Path(frontend_root) if frontend_root is not None else None
        )
        self.debug_sessions = debug_sessions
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
        env["PAGEINDEX_DEBUG_SESSIONS"] = (
            "true" if self.debug_sessions else "false"
        )
        return env

    def _agent_environment(self, base_environment: Mapping[str, str]) -> dict[str, str]:
        env = dict(base_environment)
        env["PAGEINDEX_WORKSPACE"] = str(self.workspace)
        env["PAGEINDEX_SESSION_DB"] = str(self.session_db)
        env["PAGEINDEX_AGENT_CONFIG"] = str(self.agent_config_path_run)
        env["PAGEINDEX_API_BASE_URL"] = self.backend_url
        if self.frontend_root is not None:
            env["PAGEINDEX_AGENT_FRONTEND_DIR"] = str(self.frontend_root)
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
            "namespace": self.namespace,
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
    "CORPUS_LOCK_RELATIVE",
    "CORPUS_STATE_RELATIVE",
    "CORPUS_WORKSPACE_RELATIVE",
    "CorpusStateError",
    "IsolatedServices",
    "IsolationError",
    "SharedCorpus",
    "backend_code_sha256",
    "corpus_fingerprint",
    "ensure_run_dirs",
    "find_free_port",
    "generate_agent_toml",
]

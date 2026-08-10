"""Safety-contract tests for isolation path handling and Agent TOML generation.

These tests exercise pure logic only (no service subprocess launch): free-port
selection, run-specific Agent TOML overrides, and rejection of dangerous
reuse of default production paths.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from evaluation.isolation import (
    IsolatedServices,
    SharedCorpus,
    IsolationError,
    backend_code_sha256,
    corpus_fingerprint,
    _write_toml,
    _resolve_danger_paths,
    backend_ready_url,
    ensure_run_dirs,
    find_free_port,
    generate_agent_toml,
)


def test_backend_ready_url_uses_existing_catalog_endpoint() -> None:
    assert backend_ready_url("http://127.0.0.1:18000/") == (
        "http://127.0.0.1:18000/agent/documents"
    )


def test_find_free_port_returns_usable_localhost_port() -> None:
    import socket

    port = find_free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))
        assert sock.getsockname()[1] == port


def test_ensure_run_dirs_layout(tmp_path: Path) -> None:
    dirs = ensure_run_dirs("run-test", repo_root=tmp_path)
    assert dirs["artifacts"] == tmp_path / ".local" / "artifacts" / "ragas" / "run-test"
    assert dirs["runtime"] == tmp_path / ".local" / "runtime" / "ragas" / "run-test"
    assert dirs["scratch"] == tmp_path / ".local" / "scratch" / "ragas" / "run-test"
    for path in dirs.values():
        assert path.is_dir()


def test_ensure_run_dirs_supports_custom_namespace(tmp_path: Path) -> None:
    dirs = ensure_run_dirs(
        "run-live",
        repo_root=tmp_path,
        namespace="agent-dual-query-fusion",
    )
    assert dirs["artifacts"] == (
        tmp_path / ".local" / "artifacts" / "agent-dual-query-fusion" / "run-live"
    )
    assert dirs["runtime"] == (
        tmp_path / ".local" / "runtime" / "agent-dual-query-fusion" / "run-live"
    )
    assert dirs["scratch"] == (
        tmp_path / ".local" / "scratch" / "agent-dual-query-fusion" / "run-live"
    )


def test_isolated_services_exposes_namespace_frontend_and_debug_session(
    tmp_path: Path,
) -> None:
    services = IsolatedServices(
        run_id="run-live",
        repo_root=tmp_path,
        namespace="agent-dual-query-fusion",
        frontend_root=tmp_path / "frontend",
        debug_sessions=True,
    )
    backend_env = services._backend_environment({})
    agent_env = services._agent_environment({})

    assert services.namespace == "agent-dual-query-fusion"
    assert services.frontend_root == tmp_path / "frontend"
    assert backend_env["PAGEINDEX_DEBUG_SESSIONS"] == "true"
    assert agent_env["PAGEINDEX_AGENT_FRONTEND_DIR"] == str(
        tmp_path / "frontend"
    )


def test_generate_agent_toml_overrides_only_storage_and_base_url(tmp_path: Path) -> None:
    source = tmp_path / "agent.toml"
    source.write_text(
        "active_profile = \"gpt-responses\"\n"
        "[pageindex]\nbase_url = \"http://127.0.0.1:8000\"\ntimeout_seconds = 300\n"
        "[storage]\nsqlite_path = \".local/runtime/agent/agent.db\"\n"
        "[runtime]\nmax_actions = 24\n"
        "[profiles.gpt-responses]\nprovider = \"openai\"\nmodel = \"gpt-5.6-luna\"\n"
        "[profiles.deepseek-v4-flash]\nprovider = \"deepseek\"\nmodel = \"deepseek-v4-flash\"\n",
        encoding="utf-8",
    )
    data = generate_agent_toml(
        source,
        sqlite_path=tmp_path / "isolated" / "agent.db",
        pageindex_base_url="http://127.0.0.1:8123",
        active_profile="deepseek-v4-flash",
    )
    assert data["storage"]["sqlite_path"] == str(tmp_path / "isolated" / "agent.db")
    assert data["pageindex"]["base_url"] == "http://127.0.0.1:8123"
    assert data["pageindex"]["timeout_seconds"] == 300  # untouched
    assert data["runtime"]["max_actions"] == 24  # untouched
    assert data["active_profile"] == "deepseek-v4-flash"
    assert "gpt-responses" in data["profiles"]


def test_generate_agent_toml_rejects_unknown_profile(tmp_path: Path) -> None:
    source = tmp_path / "agent.toml"
    source.write_text(
        "active_profile = \"a\"\n[pageindex]\nbase_url = \"http://x\"\n"
        "[storage]\nsqlite_path = \"db\"\n[profiles.a]\nprovider = \"openai\"\nmodel = \"m\"\n",
        encoding="utf-8",
    )
    with pytest.raises(IsolationError, match="Unknown Agent profile"):
        generate_agent_toml(
            source,
            sqlite_path=tmp_path / "db",
            pageindex_base_url="http://x",
            active_profile="nope",
        )


def test_generate_agent_toml_roundtrip_preserves_dotted_profile_names(
    tmp_path: Path,
) -> None:
    source = tmp_path / "agent.toml"
    source.write_text(
        "active_profile = \"gpt-5.6-sol\"\n"
        "[pageindex]\nbase_url = \"http://127.0.0.1:8000\"\ntimeout_seconds = 300\n"
        "[storage]\nsqlite_path = \".local/runtime/agent/agent.db\"\n"
        "[runtime]\nmax_actions = 24\n"
        "[profiles.\"gpt-5.6-sol\"]\nprovider = \"openai\"\nmodel = \"gpt-5.6-sol\"\n",
        encoding="utf-8",
    )
    data = generate_agent_toml(
        source,
        sqlite_path=tmp_path / "isolated" / "agent.db",
        pageindex_base_url="http://127.0.0.1:8123",
    )
    rendered = tmp_path / "rendered.toml"
    _write_toml(rendered, data)
    parsed = tomllib.loads(rendered.read_text(encoding="utf-8"))
    assert "gpt-5.6-sol" in parsed["profiles"]
    assert parsed["active_profile"] == "gpt-5.6-sol"
    assert parsed["profiles"]["gpt-5.6-sol"]["model"] == "gpt-5.6-sol"


def test_danger_path_rejects_default_workspace(tmp_path: Path) -> None:
    repo_root = tmp_path
    with pytest.raises(IsolationError, match="workspace"):
        _resolve_danger_paths(
            repo_root / "workspace",
            repo_root / ".local" / "scratch" / "agent.db",
            repo_root / ".local" / "scratch" / "sessions.sqlite3",
            repo_root,
        )


def test_danger_path_rejects_default_agent_db(tmp_path: Path) -> None:
    repo_root = tmp_path
    with pytest.raises(IsolationError, match="agent database"):
        _resolve_danger_paths(
            repo_root / ".local" / "scratch" / "workspace",
            repo_root / ".local" / "runtime" / "agent" / "agent.db",
            repo_root / ".local" / "scratch" / "sessions.sqlite3",
            repo_root,
        )


def test_danger_path_rejects_default_session_db(tmp_path: Path) -> None:
    repo_root = tmp_path
    with pytest.raises(IsolationError, match="session database"):
        _resolve_danger_paths(
            repo_root / ".local" / "scratch" / "workspace",
            repo_root / ".local" / "scratch" / "agent.db",
            repo_root / ".local" / "runtime" / "sessions.sqlite3",
            repo_root,
        )


def test_isolated_paths_are_accepted(tmp_path: Path) -> None:
    repo_root = tmp_path
    _resolve_danger_paths(
        repo_root / ".local" / "scratch" / "ragas" / "run-x" / "workspace",
        repo_root / ".local" / "scratch" / "ragas" / "run-x" / "agent.db",
        repo_root / ".local" / "scratch" / "ragas" / "run-x" / "sessions.sqlite3",
        repo_root,
    )  # should not raise


def _shared_corpus(tmp_path: Path, *, corpus_sha256: str = "A" * 64) -> SharedCorpus:
    return SharedCorpus(
        repo_root=tmp_path,
        corpus_sha256=corpus_sha256,
        backend_code_sha256="B" * 64,
        backend_settings={"model": "deepseek-v4-flash", "llm_wire_api": "responses"},
    )


def test_corpus_fingerprint_is_deterministic_and_sensitive() -> None:
    settings = {"model": "deepseek-v4-flash", "llm_wire_api": "responses"}
    code = "C" * 64
    first = corpus_fingerprint(
        corpus_sha256="A" * 64, backend_code_sha256=code, backend_settings=settings
    )
    assert first == corpus_fingerprint(
        corpus_sha256="A" * 64, backend_code_sha256=code, backend_settings=settings
    )
    assert first != corpus_fingerprint(
        corpus_sha256="B" * 64, backend_code_sha256=code, backend_settings=settings
    )
    assert first != corpus_fingerprint(
        corpus_sha256="A" * 64, backend_code_sha256="D" * 64, backend_settings=settings
    )
    assert first != corpus_fingerprint(
        corpus_sha256="A" * 64,
        backend_code_sha256=code,
        backend_settings={"model": "other", "llm_wire_api": "responses"},
    )


def test_backend_code_sha256_is_deterministic_and_scoped(tmp_path: Path) -> None:
    index_tree = tmp_path / "index_tree"
    (index_tree / "api").mkdir(parents=True)
    (index_tree / "api" / "__init__.py").write_text("def x():\n    return 1\n", encoding="utf-8")
    data_dir = index_tree / "flash" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "dictionaries.json").write_text('{"a": 1}\n', encoding="utf-8")
    (data_dir / "__pycache__").mkdir()
    (data_dir / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"pyc")
    first = backend_code_sha256(tmp_path)
    assert first == backend_code_sha256(tmp_path)
    # Bytecode caches are excluded: adding one must not change the hash.
    (index_tree / "api" / "__pycache__").mkdir()
    (index_tree / "api" / "__pycache__" / "y.cpython-312.pyc").write_bytes(b"pyc")
    assert backend_code_sha256(tmp_path) == first
    # A source edit changes the hash.
    (index_tree / "api" / "__init__.py").write_text("def x():\n    return 2\n", encoding="utf-8")
    assert backend_code_sha256(tmp_path) != first


def test_shared_corpus_reuse_requires_matching_fingerprint(tmp_path: Path) -> None:
    corpus = _shared_corpus(tmp_path)
    corpus.acquire()
    try:
        assert not corpus.reusable()
        corpus.clear_workspace()
        corpus.save_state({"papers/a.pdf": "doc_1"})
        (corpus.workspace_dir / "workspace.json").write_text("{}", encoding="utf-8")
        assert corpus.reusable()
        assert corpus.load_state()["doc_map"] == {"papers/a.pdf": "doc_1"}
    finally:
        corpus.release()
    assert not corpus.lock_path.exists()

    changed = _shared_corpus(tmp_path, corpus_sha256="B" * 64)
    assert not changed.reusable()


def test_shared_corpus_lock_blocks_a_second_run(tmp_path: Path, monkeypatch) -> None:
    first = _shared_corpus(tmp_path)
    second = _shared_corpus(tmp_path)
    # Avoid probing the real process table from a test; simulate a live owner.
    monkeypatch.setattr("evaluation.isolation._pid_alive", lambda pid: True)
    first.acquire()
    try:
        with pytest.raises(IsolationError, match="another evaluation run"):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_shared_corpus_lock_steals_a_stale_marker(tmp_path: Path) -> None:
    first = _shared_corpus(tmp_path)
    first.acquire()
    first.lock_path.write_text(
        json.dumps({"pid": -1, "services": None}), encoding="utf-8"
    )
    second = _shared_corpus(tmp_path)
    second.acquire()  # dead owner marker is stale and can be stolen
    second.release()


def test_shared_corpus_refuses_to_clear_outside_workspace(tmp_path: Path) -> None:
    corpus = _shared_corpus(tmp_path)
    target = tmp_path / "elsewhere"
    target.mkdir(parents=True, exist_ok=True)
    (target / "precious.txt").write_text("keep", encoding="utf-8")
    original = corpus.workspace_dir
    corpus.workspace_dir = target
    try:
        with pytest.raises(IsolationError, match="Refusing to clear"):
            corpus.clear_workspace()
    finally:
        corpus.workspace_dir = original
    assert (target / "precious.txt").read_text(encoding="utf-8") == "keep"

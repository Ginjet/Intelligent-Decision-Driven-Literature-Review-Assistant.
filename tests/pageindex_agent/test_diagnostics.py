from __future__ import annotations

from pageindex_agent.diagnostics import configure_diagnostics, log_exception


def test_local_traceback_is_recorded_without_environment_secret(tmp_path, monkeypatch):
    secret = "test-diagnostics-secret-123"
    monkeypatch.setenv("TEST_AGENT_API_KEY", secret)
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)

    try:
        raise RuntimeError(f"Authorization: Bearer {secret}")
    except RuntimeError as error:
        log_exception("pageindex_agent.test", "fixture failure", error, token=secret)

    recorded = (log_dir / "agent.log").read_text(encoding="utf-8")
    assert "Traceback" in recorded
    assert "RuntimeError" in recorded
    assert secret not in recorded
    assert "[REDACTED]" in recorded
    configure_diagnostics()

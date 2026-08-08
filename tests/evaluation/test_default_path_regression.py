"""Default-path regression: production modules must never load Ragas.

Importing the Agent Gateway, the Agent bootstrap, and the PageIndex backend
must leave ``ragas`` out of ``sys.modules`` and must not require any evaluation
environment variable.
"""

from __future__ import annotations

import sys


def _ragas_loaded() -> bool:
    return any(name == "ragas" or name.startswith("ragas.") for name in sys.modules)


def test_importing_production_modules_never_loads_ragas() -> None:
    for name in list(sys.modules):
        if name == "ragas" or name.startswith("ragas."):
            del sys.modules[name]
    import pageindex_agent.bootstrap  # noqa: F401
    import pageindex_agent.gateway.app  # noqa: F401
    import index_tree.api.app  # noqa: F401

    assert not _ragas_loaded()


def test_refusal_judge_import_never_loads_ragas() -> None:
    for name in list(sys.modules):
        if name == "ragas" or name.startswith("ragas."):
            del sys.modules[name]
    import evaluation.refusal_judge  # noqa: F401

    assert not _ragas_loaded()


def test_default_agent_config_does_not_require_eval_env(monkeypatch) -> None:
    for key in ("OPENCODE_GO_API_KEY", "OPENAI_EVAL_API_KEY", "PAGEINDEX_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    import pageindex_agent.config as agent_config

    config = agent_config.load_agent_config()
    assert config.active_profile in config.profiles

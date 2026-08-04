"""唯一 composition root for the local Agent."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .application import AgentApplicationService
from .config import AgentConfig, load_agent_config
from .infrastructure.model_adapter import ModelAdapter
from .infrastructure.pageindex_http import PageIndexHTTPClient
from .infrastructure.sqlite_repository import SQLiteConversationRepository
from .research.graph import ResearchTurnRunner


def build_application(
    config: AgentConfig | None = None,
    *,
    api_key: str | None = None,
    model_client: Any | None = None,
    config_path: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> AgentApplicationService:
    active_config = config or load_agent_config(config_path, environ=environ)
    profile = active_config.profile()
    if api_key is not None:
        key = api_key
    elif environ is not None:
        key = active_config.api_key(environ=environ)
    else:
        key = active_config.api_key()
    repository = SQLiteConversationRepository(active_config.storage.sqlite_path)
    pageindex = PageIndexHTTPClient(
        active_config.pageindex.base_url,
        active_config.pageindex.timeout_seconds,
        allow_degraded_search=active_config.runtime.allow_degraded_search,
    )
    management = pageindex.management_view()
    research = pageindex.research_view()
    adapter = ModelAdapter(
        profile,
        key,
        client=model_client,
        timeout_seconds=active_config.runtime.model_timeout_seconds,
        retry_attempts=active_config.runtime.model_retry_attempts,
        retry_backoff_seconds=active_config.runtime.model_retry_backoff_seconds,
    )
    runner = ResearchTurnRunner(
        research,
        adapter.new_session,
        max_actions=active_config.runtime.max_actions,
        max_no_progress_actions=active_config.runtime.max_no_progress_actions,
        max_visual_actions=active_config.runtime.max_visual_actions,
    )
    application = AgentApplicationService(repository, management, runner, active_config.runtime)
    application.startup()
    return application


__all__ = ["build_application"]

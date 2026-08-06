"""唯一 composition root for the local Agent."""

from __future__ import annotations

from collections.abc import Mapping
import os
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
    trace_store = None
    try:
        observability = __import__("index_tree.observability.session_store", fromlist=["SessionStore"])
        trace_path = (environ or os.environ).get("PAGEINDEX_SESSION_DB", ".local/runtime/sessions.sqlite3")
        trace_store = observability.SessionStore(trace_path)
    except Exception:
        # Agent functionality remains usable in environments where optional
        # debug storage is unavailable; the run itself still fails visibly in
        # the application result if the provider or backend fails.
        trace_store = None
    application = AgentApplicationService(
        repository,
        management,
        runner,
        active_config.runtime,
        trace_store=trace_store,
        model_profile=profile,
        context_resolver=adapter.resolve_context,
    )
    # The gateway uses this public research view for revision-bound evidence
    # previews; it never receives the PageIndex client or filesystem paths.
    application.research_view = research
    application.startup()
    return application


__all__ = ["build_application"]

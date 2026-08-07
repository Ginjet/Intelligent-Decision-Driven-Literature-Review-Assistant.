"""FastAPI gateway for the local research workspace."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any, AsyncIterator, Mapping

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from ..application import AgentApplicationService, AttemptOwnershipLost, PauseRequested
from ..config import AgentConfig, load_agent_config
from ..domain import Attempt
from ..diagnostics import log_exception
from .commands import run_idempotent
from .dto import (
    BatchDocumentDeleteRequest,
    CommandRequest,
    ModelSelectionRequest,
    RenameRequest,
    ScopeRequest,
    SubmitRequest,
    conversation_payload,
    document_payload,
    envelope,
    failure_envelope,
    turn_payload,
)
from .evidence import EvidenceGatewayError, document_source as evidence_document_source, pdf as evidence_pdf, preview as evidence_preview
from .events import EventStore


class GatewayError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 400, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


_MODEL_DISPLAY_NAMES = {
    "deepseek-v4-flash": "DeepSeek V4 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "gpt-5.6-luna": "GPT 5.6 Luna",
    "gpt-5.6-sol": "GPT 5.6 Sol",
    "gpt-5.6-terra": "GPT 5.6 Terra",
}


def _frontend_root(value: str | Path | None) -> Path:
    if value is not None:
        return Path(value)
    configured = os.environ.get("PAGEINDEX_AGENT_FRONTEND_DIR", "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / "ui" / "history_component_frontend" / "dist"


def _attempt_id(turn_id: str) -> str:
    return f"attempt_{turn_id}_001"


def _latest_attempt(application: AgentApplicationService, turn_id: str) -> Attempt | None:
    reader = getattr(_repository(application), "latest_attempt", None)
    return reader(turn_id) if callable(reader) else None


def _attempt_checkpoint_available(application: AgentApplicationService, attempt: Attempt | None) -> bool:
    if attempt is None:
        return False
    reader = getattr(_repository(application), "load_latest_checkpoint", None)
    if not callable(reader):
        return False
    checkpoint = reader(attempt.attempt_id)
    if checkpoint is None:
        return False
    try:
        from ..research.checkpoint import ResearchCheckpointState

        ResearchCheckpointState.model_validate(checkpoint.state)
    except Exception:
        return False
    return True


def _execution_view(application: AgentApplicationService, turn: Any, attempt: Attempt | None = None) -> dict[str, Any]:
    attempt = attempt or _latest_attempt(application, turn.turn_id)
    available = _attempt_checkpoint_available(application, attempt)
    if turn.status == "completed" or (attempt is not None and attempt.status == "completed"):
        public_status, action = "completed", None
    elif attempt is not None and attempt.status == "running":
        public_status, action = "running", "pause"
    elif attempt is not None and attempt.status == "paused":
        public_status, action = ("paused", "continue") if available else ("unrecoverable_error", None)
    elif attempt is not None and attempt.status == "interrupted":
        public_status, action = ("recoverable_error", "resume_from_checkpoint") if available else ("unrecoverable_error", None)
    elif attempt is not None and attempt.status == "error":
        retryable = bool(getattr(getattr(turn, "failure", None), "retryable", False))
        public_status, action = ("recoverable_error", "resume_from_checkpoint") if available and retryable else ("unrecoverable_error", None)
    else:
        public_status, action = "unrecoverable_error", None
    return {
        "attemptId": attempt.attempt_id if attempt else None,
        "attemptNumber": attempt.attempt_number if attempt else None,
        "publicStatus": public_status,
        "primaryAction": action,
        "checkpointAvailable": available,
        "status": attempt.status if attempt else None,
        "errorCode": attempt.error_code if attempt else None,
        "errorMessage": attempt.error_message if attempt else None,
    }


def _repository(application: AgentApplicationService) -> Any:
    return application.repository


def _active_turn(application: AgentApplicationService) -> tuple[str, str] | None:
    for conversation in application.list_conversations():
        turns = _repository(application).list_turns(conversation.conversation_id)
        for turn in turns:
            if turn.status == "running":
                return turn.turn_id, conversation.conversation_id
    return None


def _turn_messages(application: AgentApplicationService, conversation_id: str, turn_id: str) -> list[Any]:
    _turns, messages = application.history(conversation_id)
    return [message for message in messages if message.turn_id == turn_id]


def _safe_exception(error: Exception) -> GatewayError:
    if isinstance(error, GatewayError):
        return error
    if isinstance(error, EvidenceGatewayError):
        return GatewayError(error.code, str(error), status_code=error.status_code)
    if isinstance(error, ValidationError):
        return GatewayError("invalid_request", "Request validation failed.", status_code=422)
    if isinstance(error, KeyError):
        return GatewayError("not_found", "The requested workspace object was not found.", status_code=404)
    if isinstance(error, ValueError):
        return GatewayError("invalid_request", str(error), status_code=422)
    return GatewayError("internal_error", "The workspace could not complete the request.", status_code=500)


def _require_application(request: Request) -> AgentApplicationService:
    application = getattr(request.app.state, "application", None)
    if application is None:
        error = getattr(request.app.state, "bootstrap_error", None)
        raise GatewayError(
            "agent_unavailable",
            "The Agent gateway is not configured.",
            status_code=503,
            details={"reason": str(error)[:200] if error else "application_unavailable"},
        )
    return application


def _model_profile_payload(
    config: AgentConfig,
    profile_id: str,
) -> dict[str, Any]:
    profile = config.profile(profile_id)
    try:
        config.api_key(profile_id)
        credential_status = "configured"
    except Exception:
        credential_status = "missing"
    return {
        "profileId": profile_id,
        "displayName": _MODEL_DISPLAY_NAMES.get(profile.model, profile.model),
        "provider": profile.provider,
        "model": profile.model,
        "credentialStatus": credential_status,
        "capabilities": {
            "vision": profile.vision,
            "structuredOutput": profile.structured_output,
            "toolCalling": profile.tool_calling,
        },
    }


def _model_selection_payload(request: Request) -> dict[str, Any]:
    config = getattr(request.app.state, "config", None)
    if not isinstance(config, AgentConfig):
        raise GatewayError(
            "model_configuration_unavailable",
            "Model profiles are not configured.",
            status_code=503,
        )
    pending = getattr(request.app.state, "pending_profile_id", None)
    if pending not in config.profiles:
        pending = None
    return {
        "activeProfileId": config.active_profile,
        "pendingProfileId": pending,
        "selectedProfileId": pending or config.active_profile,
        "items": [
            _model_profile_payload(config, profile_id)
            for profile_id in config.profiles
        ],
    }


def _apply_pending_model(request: Request) -> AgentApplicationService:
    current = _require_application(request)
    config = getattr(request.app.state, "config", None)
    pending = getattr(request.app.state, "pending_profile_id", None)
    if not isinstance(config, AgentConfig) or not isinstance(pending, str):
        return current
    if pending == config.active_profile:
        request.app.state.pending_profile_id = None
        return current

    next_config = config.model_copy(deep=True)
    next_config.active_profile = pending
    try:
        next_config.api_key()
        from ..bootstrap import build_application

        replacement = build_application(next_config)
    except Exception as exc:
        raise GatewayError(
            "model_activation_failed",
            "The selected model could not be activated for this turn.",
            status_code=503,
            details={"profileId": pending, "reason": type(exc).__name__},
        ) from exc

    owned_current = bool(getattr(request.app.state, "owns_application", False))
    request.app.state.application = replacement
    request.app.state.config = next_config
    request.app.state.pending_profile_id = None
    request.app.state.bootstrap_error = None
    request.app.state.owns_application = True
    if owned_current:
        current.close()
    return replacement


def _write_sse(event: dict[str, Any]) -> str:
    if "comment" in event:
        return ": keep-alive\n\n"
    return f"id: {event['id']}\nevent: {event['event']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


def _trace_event_payload(event: Any) -> dict[str, Any]:
    return {
        "id": event.event_id,
        "event": event.kind,
        "turnId": event.turn_id,
        "attemptId": event.attempt_id,
        "seq": event.seq,
        "createdAt": event.created_at,
        "data": dict(event.payload),
    }


def _publish_committed_events(request: Request, application: AgentApplicationService, turn_id: str, attempt_id: str) -> None:
    reader = getattr(_repository(application), "list_turn_events", None)
    publisher = getattr(request.app.state.events, "publish_committed", None)
    if not callable(reader) or not callable(publisher):
        return
    for event in reader(turn_id):
        if event.attempt_id == attempt_id:
            publisher(_trace_event_payload(event))


def _append_public_event(request: Request, application: AgentApplicationService, attempt_id: str, turn_id: str, kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    append = getattr(_repository(application), "append_public_event", None)
    if callable(append):
        event = append(turn_id, attempt_id, kind, payload)
        result = _trace_event_payload(event)
        request.app.state.events.publish_committed(result)
        return result
    return request.app.state.events.append(attempt_id, turn_id, kind, dict(payload))


def _progress_payload(event: Any) -> dict[str, Any]:
    return {
        "message": event.message,
        "toolName": event.tool_name,
        "objective": event.objective,
        "locator": dict(event.locator or {}),
        "effect": dict(event.effect or {}),
        "handleKinds": list(event.handle_kinds),
        "observationCount": event.observation_count,
        "budget": dict(event.budget or {}),
        "errorCode": event.error_code,
        "retryable": event.retryable,
    }


def _health(application: AgentApplicationService | None, config: AgentConfig | None, frontend: Path, bootstrap_error: Exception | None) -> dict[str, Any]:
    agent_status = "ready" if application is not None else "failed"
    db_status = "ready" if application is not None else "unavailable"
    pageindex_status = "unavailable"
    if application is not None:
        try:
            application.management.list_document_refs()
            pageindex_status = "ready"
        except Exception:
            pageindex_status = "unavailable"
    profile_status = "ready" if config is not None and application is not None else "failed"
    frontend_status = "ready" if frontend.is_dir() and (frontend / "index.html").is_file() else "missing"
    components = {
        "agent": {"status": agent_status},
        "agentDb": {"status": db_status, "pathConfigured": bool(config)},
        "pageindex": {"status": pageindex_status},
        "frontendBuild": {"status": frontend_status, "path": str(frontend) if frontend_status == "ready" else None},
        "modelProfile": {"status": profile_status, "name": config.active_profile if config else None},
    }
    status = "ok" if all(item["status"] == "ready" for item in components.values()) else "degraded"
    return {"status": status, "components": components, "error": str(bootstrap_error)[:200] if bootstrap_error else None}


def _launch_attempt(
    request: Request,
    application: AgentApplicationService,
    turn: Any,
    attempt: Attempt,
    *,
    restored_context: Any | None = None,
    recovery_context: Mapping[str, Any] | None = None,
    state_data: Mapping[str, Any] | None = None,
    phase_data: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    repository = _repository(application)
    attempt_id = attempt.attempt_id
    _append_public_event(
        request,
        application,
        attempt_id,
        turn.turn_id,
        "state",
        dict(state_data or {"status": "running", "attemptNumber": attempt.attempt_number}),
    )
    if phase_data is not None:
        _append_public_event(request, application, attempt_id, turn.turn_id, "phase", dict(phase_data))
    pause_event = Event()
    with request.app.state.execution_lock:
        request.app.state.executions[turn.turn_id] = pause_event

    def progress(event: Any) -> None:
        current = repository.get_attempt(attempt_id)
        if current is not None and current.status == "running":
            _append_public_event(request, application, attempt_id, turn.turn_id, event.kind, _progress_payload(event))

    def execute() -> None:
        try:
            application.execute_attempt(
                turn.turn_id,
                attempt_id,
                progress,
                should_pause=pause_event.is_set,
                restored_context=restored_context,
                recovery_context=recovery_context,
            )
            _publish_committed_events(request, application, turn.turn_id, attempt_id)
            current = repository.get_attempt(attempt_id)
            if current is None or current.status not in {"completed", "error"}:
                return
        except (AttemptOwnershipLost, PauseRequested):
            _publish_committed_events(request, application, turn.turn_id, attempt_id)
            return
        except Exception as exc:
            log_exception("pageindex_agent.gateway", "background research attempt failed", exc, turn_id=turn.turn_id, attempt_id=attempt_id)
            current = repository.get_attempt(attempt_id)
            if current is not None and current.status == "running":
                repository.set_attempt_status(attempt_id, "error", error_code="internal_error", error_message="研究执行失败。")
                _publish_committed_events(request, application, turn.turn_id, attempt_id)
        finally:
            with request.app.state.execution_lock:
                request.app.state.executions.pop(turn.turn_id, None)
                request.app.state.execution_threads.pop(turn.turn_id, None)

    thread = Thread(target=execute, name=f"agent-attempt-{attempt_id}", daemon=True)
    with request.app.state.execution_lock:
        request.app.state.execution_threads[turn.turn_id] = thread
    thread.start()
    status = "recovering" if recovery_context and recovery_context.get("reason") == "error_recovery" else "running"
    return envelope(conversation_id=turn.conversation_id, turn_id=turn.turn_id, attempt_id=attempt_id, status=status, data={"turnId": turn.turn_id, "attemptId": attempt_id, "attemptNumber": attempt.attempt_number, "status": "running"})


def _start_turn(request: Request, conversation_id: str, question: str, *, command_id: str, retry_of_turn_id: str | None = None, hide_turn_id: str | None = None) -> dict[str, Any]:
    application = _require_application(request)
    if _active_turn(application) is not None:
        raise GatewayError("active_turn_conflict", "Only one research turn can run at a time.", status_code=409)
    application = _apply_pending_model(request)
    conversation = application.get_conversation(conversation_id)
    question = question.strip()
    if not question:
        raise GatewayError("invalid_request", "Question cannot be empty.", status_code=422)
    if not conversation.scope_doc_ids:
        raise GatewayError("scope_required", "Select at least one document before asking a question.", status_code=409)
    repository = _repository(application)
    profile = getattr(application, "model_profile", None)
    profile_snapshot = profile.model_dump(mode="json") if callable(getattr(profile, "model_dump", None)) else {}
    begin = getattr(repository, "begin_turn_with_attempt", None)
    if callable(begin):
        turn, attempt = begin(
            conversation_id,
            question,
            conversation.scope_doc_ids,
            retry_of_turn_id=retry_of_turn_id,
            profile_snapshot=profile_snapshot,
            protocol_fingerprint=str(getattr(profile, "tool_schema_version", "unconfigured")),
            initial_checkpoint={"turn_id": f"pending:{conversation_id}", "scope_doc_ids": list(conversation.scope_doc_ids)},
        )
    else:
        turn = repository.begin_turn(conversation_id, question, conversation.scope_doc_ids, retry_of_turn_id)
        attempt_id = _attempt_id(turn.turn_id)
        repository.create_attempt(attempt_id, turn.turn_id, profile_snapshot=profile_snapshot)
        attempt = repository.get_attempt(attempt_id)
    if hide_turn_id:
        mark_hidden = getattr(repository, "mark_turn_rewritten", None)
        if callable(mark_hidden):
            mark_hidden(hide_turn_id, turn.turn_id)
    return _launch_attempt(
        request,
        application,
        turn,
        attempt,
        state_data={
            "status": "running",
            "attemptNumber": attempt.attempt_number,
            "scopeDocIds": turn.scope_doc_ids,
            "commandId": command_id,
        },
        phase_data={"label": "研究已开始", "message": "正在冻结文档范围和 revision。"},
    )


def create_app(
    application: AgentApplicationService | None = None,
    *,
    config: AgentConfig | None = None,
    frontend_dir: str | Path | None = None,
) -> FastAPI:
    """Create a standalone local gateway, optionally with injected services for tests."""

    active_config = config
    bootstrap_error: Exception | None = None
    active_application = application
    if active_application is None:
        try:
            active_config = active_config or load_agent_config()
            from ..bootstrap import build_application

            active_application = build_application(active_config)
        except Exception as exc:
            bootstrap_error = exc

    frontend = _frontend_root(frontend_dir)
    event_path = (
        active_config.storage.sqlite_path
        if active_config is not None
        else getattr(getattr(active_application, "repository", None), "path", Path(".local/runtime/agent/agent.db"))
    )
    event_store = EventStore(event_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        with app.state.execution_lock:
            execution_threads = list(app.state.execution_threads.values())
        for thread in execution_threads:
            thread.join(timeout=5)
        event_store.close()
        current_application = getattr(app.state, "application", None)
        if getattr(app.state, "owns_application", False) and current_application is not None:
            current_application.close()

    app = FastAPI(title="PageIndex Agent Workspace", version="0.1.0", lifespan=lifespan)
    app.state.application = active_application
    app.state.owns_application = application is None and active_application is not None
    app.state.bootstrap_error = bootstrap_error
    app.state.config = active_config
    app.state.pending_profile_id: str | None = None
    app.state.frontend_dir = frontend
    app.state.events = event_store
    app.state.execution_lock = RLock()
    app.state.executions: dict[str, Event] = {}
    app.state.execution_threads: dict[str, Thread] = {}

    @app.exception_handler(GatewayError)
    async def gateway_error_handler(_request: Request, exc: GatewayError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=failure_envelope(exc.code, exc.message, details=exc.details),
        )

    @app.exception_handler(Exception)
    async def gateway_unexpected_handler(_request: Request, exc: Exception) -> JSONResponse:
        log_exception("pageindex_agent.gateway", "gateway request failed", exc)
        error = _safe_exception(exc)
        return JSONResponse(status_code=error.status_code, content=failure_envelope(error.code, error.message, details=error.details))

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        return _health(
            getattr(request.app.state, "application", None),
            getattr(request.app.state, "config", None),
            frontend,
            getattr(request.app.state, "bootstrap_error", None),
        )

    @app.get("/api/v1/models")
    def models(request: Request) -> dict[str, Any]:
        return envelope(status="ready", data=_model_selection_payload(request))

    @app.put("/api/v1/models/selection")
    async def select_model(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        config = getattr(request.app.state, "config", None)
        if not isinstance(config, AgentConfig):
            raise GatewayError(
                "model_configuration_unavailable",
                "Model profiles are not configured.",
                status_code=503,
            )
        body = ModelSelectionRequest.model_validate(await request.json())
        if body.profile_id not in config.profiles:
            raise GatewayError(
                "unknown_model_profile",
                "The selected model profile is unavailable.",
                status_code=404,
                details={"profileId": body.profile_id},
            )
        try:
            config.api_key(body.profile_id)
        except Exception as exc:
            raise GatewayError(
                "model_credentials_missing",
                "The selected model profile is missing its API credentials.",
                status_code=503,
                details={"profileId": body.profile_id},
            ) from exc
        active = _active_turn(service)
        with request.app.state.execution_lock:
            request.app.state.pending_profile_id = (
                None if body.profile_id == config.active_profile else body.profile_id
            )
        payload = _model_selection_payload(request)
        payload.update(
            {
                "appliesTo": "next_turn",
                "activeTurnId": active[0] if active else None,
            }
        )
        return envelope(
            status="scheduled" if payload["pendingProfileId"] else "active",
            data=payload,
        )

    @app.get("/api/v1/bootstrap")
    def bootstrap(request: Request, conversation_id: str | None = Query(default=None, alias="conversationId")) -> dict[str, Any]:
        service = _require_application(request)
        conversations = []
        for value in service.list_conversations():
            turns = _repository(service).list_turns(value.conversation_id)
            active_status = next((item.status for item in turns if item.status == "running"), "idle")
            conversations.append(conversation_payload(value, turn_count=len(turns), active_status=active_status))
        documents = [document_payload(item) for item in service.list_documents()]
        current = service.get_conversation(conversation_id) if conversation_id else (service.list_conversations()[0] if service.list_conversations() else None)
        scope_ids = current.scope_doc_ids if current else []
        scope_documents = [item for item in documents if item["docId"] in scope_ids]
        return envelope(
            status="ready",
            data={
                "conversations": conversations,
                "documents": documents,
                "scope": {"conversationId": current.conversation_id if current else None, "docIds": scope_ids, "documents": scope_documents, "empty": not scope_ids},
                "currentConversationId": current.conversation_id if current else None,
                "capabilities": {"sse": True, "pause": True, "evidence": True, "trace": True},
            },
        )

    @app.get("/api/v1/conversations")
    def list_conversations(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        values = []
        for conversation in service.list_conversations():
            turns = _repository(service).list_turns(conversation.conversation_id)
            active = next((turn.status for turn in turns if turn.status == "running"), "idle")
            values.append(conversation_payload(conversation, turn_count=len(turns), active_status=active))
        return envelope(data={"items": values})

    @app.post("/api/v1/conversations", status_code=201)
    async def create_conversation(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        body = await request.json()
        title = str(body.get("title", "New research")) if isinstance(body, dict) else "New research"
        conversation = service.create_conversation(title)
        return envelope(conversation_id=conversation.conversation_id, status="created", data=conversation_payload(conversation))

    @app.patch("/api/v1/conversations/{conversation_id}")
    async def rename_conversation(conversation_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        body = RenameRequest.model_validate(await request.json())
        conversation = service.rename_conversation(conversation_id, body.title)
        return envelope(conversation_id=conversation_id, data=conversation_payload(conversation))

    @app.delete("/api/v1/conversations/{conversation_id}")
    def delete_conversation(conversation_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        active = _active_turn(service)
        if active and active[1] == conversation_id:
            raise GatewayError("active_turn_conflict", "Pause or finish the active turn before deleting this session.", status_code=409)
        service.delete_conversation(conversation_id)
        return envelope(conversation_id=conversation_id, status="deleted", data={"deleted": True})

    @app.post("/api/v1/conversations/batch-delete")
    async def batch_delete(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        body = await request.json()
        ids = body.get("conversationIds", []) if isinstance(body, dict) else []
        if not isinstance(ids, list):
            raise GatewayError("invalid_request", "conversationIds must be a list.", status_code=422)
        active = _active_turn(service)
        if active and active[1] in ids:
            raise GatewayError("active_turn_conflict", "Pause or finish the active turn before deleting this session.", status_code=409)
        deleted = service.delete_conversations(ids)
        return envelope(status="deleted", data={"deletedCount": deleted, "conversationIds": ids})

    @app.get("/api/v1/documents")
    def list_documents(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        return envelope(data={"items": [document_payload(item) for item in service.list_documents()]})

    @app.get("/api/v1/documents/{doc_id}/source", response_class=Response)
    def document_source(
        doc_id: str,
        request: Request,
        document_revision: str = Query(..., alias="documentRevision"),
    ) -> Response:
        service = _require_application(request)
        return Response(
            content=evidence_document_source(service, doc_id, document_revision),
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'inline; filename="document.pdf"',
                "Cache-Control": "private, max-age=60",
            },
        )

    @app.post("/api/v1/documents", status_code=201)
    async def upload_document(request: Request, file: UploadFile = File(...), mode: str = Form("auto")) -> dict[str, Any]:
        service = _require_application(request)
        content = await file.read()
        if not file.filename or not content:
            raise GatewayError("invalid_request", "Uploaded file must have a name and content.", status_code=422)
        document = service.upload_document(Path(file.filename).name, content, mode)
        return envelope(status="created", data=document_payload(document))

    @app.put("/api/v1/documents/{doc_id}")
    async def replace_document(doc_id: str, request: Request, file: UploadFile = File(...), mode: str = Form("auto")) -> dict[str, Any]:
        service = _require_application(request)
        active = _active_turn(service)
        if active and doc_id in service.get_conversation(active[1]).scope_doc_ids:
            raise GatewayError("active_turn_conflict", "The active research scope is frozen.", status_code=409)
        content = await file.read()
        document = service.replace_document(doc_id, Path(file.filename or "document").name, content, mode)
        return envelope(status="updated", data=document_payload(document))

    @app.delete("/api/v1/documents/{doc_id}")
    def delete_document(doc_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        active = _active_turn(service)
        if active and doc_id in service.get_conversation(active[1]).scope_doc_ids:
            raise GatewayError("active_turn_conflict", "The active research scope is frozen.", status_code=409)
        result = service.delete_document(doc_id)
        return envelope(status="deleted", data=dict(result))

    @app.post("/api/v1/documents/batch-delete")
    async def batch_delete_documents(request: Request) -> dict[str, Any]:
        service = _require_application(request)
        body = BatchDocumentDeleteRequest.model_validate(await request.json())
        document_ids = list(dict.fromkeys(body.document_ids))
        documents = {item.doc_id for item in service.list_documents()}
        missing = [doc_id for doc_id in document_ids if doc_id not in documents]
        if missing:
            raise GatewayError(
                "unknown_document",
                "One or more documents do not exist.",
                status_code=404,
                details={"documentIds": missing},
            )
        active = _active_turn(service)
        if active:
            active_scope = set(service.get_conversation(active[1]).scope_doc_ids)
            if active_scope.intersection(document_ids):
                raise GatewayError(
                    "active_turn_conflict",
                    "The active research scope is frozen.",
                    status_code=409,
                )
        deleted = service.delete_documents(document_ids)
        return envelope(
            status="deleted",
            data={"deletedCount": deleted, "documentIds": document_ids},
        )

    @app.get("/api/v1/conversations/{conversation_id}/scope")
    def get_scope(conversation_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        conversation = service.get_conversation(conversation_id)
        by_id = {item.doc_id: document_payload(item) for item in service.list_documents()}
        return envelope(conversation_id=conversation_id, data={"docIds": conversation.scope_doc_ids, "documents": [by_id[item] for item in conversation.scope_doc_ids if item in by_id], "empty": not conversation.scope_doc_ids})

    @app.put("/api/v1/conversations/{conversation_id}/scope")
    async def set_scope(conversation_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        if _active_turn(service):
            raise GatewayError("active_turn_conflict", "The active research scope is frozen.", status_code=409)
        body = ScopeRequest.model_validate(await request.json())
        conversation = service.set_scope(conversation_id, body.doc_ids)
        return envelope(conversation_id=conversation_id, data={"docIds": conversation.scope_doc_ids})

    @app.get("/api/v1/conversations/{conversation_id}/turns")
    def list_turns(conversation_id: str, request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        service = _require_application(request)
        turns, messages = service.history_window(conversation_id, offset, limit)
        by_turn: dict[str, list[Any]] = {}
        for message in messages:
            by_turn.setdefault(message.turn_id, []).append(message)
        return envelope(conversation_id=conversation_id, data={"items": [turn_payload(turn, by_turn.get(turn.turn_id), execution=_execution_view(service, turn)) for turn in turns], "offset": offset, "limit": limit})

    @app.get("/api/v1/turns/{turn_id}")
    def get_turn(turn_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        turn = _repository(service).get_turn(turn_id)
        if turn is None:
            raise GatewayError("not_found", "The requested turn was not found.", status_code=404)
        attempt = _latest_attempt(service, turn_id)
        execution = _execution_view(service, turn, attempt)
        return envelope(conversation_id=turn.conversation_id, turn_id=turn_id, attempt_id=execution["attemptId"], status=turn.status, data=turn_payload(turn, _turn_messages(service, turn.conversation_id, turn_id), execution=execution))

    @app.post("/api/v1/conversations/{conversation_id}/turns")
    async def submit_turn(conversation_id: str, request: Request) -> dict[str, Any]:
        body = SubmitRequest.model_validate(await request.json())
        return run_idempotent(request.app.state.events, body.command_id, "submit", conversation_id, lambda: _start_turn(request, conversation_id, body.question, command_id=body.command_id))

    def lifecycle(action: str):
        async def handler(turn_id: str, attempt_id: str, request: Request) -> dict[str, Any]:
            service = _require_application(request)
            turn = _repository(service).get_turn(turn_id)
            attempt = _repository(service).get_attempt(attempt_id) if turn is not None else None
            if turn is None or attempt is None or attempt.turn_id != turn_id:
                raise GatewayError("not_found", "The requested attempt was not found.", status_code=404)
            raw_body = await request.json()
            body = SubmitRequest.model_validate(raw_body) if action == "rewrite" else CommandRequest.model_validate(raw_body)
            command_id = body.command_id

            def action_body() -> dict[str, Any]:
                pause_event = request.app.state.executions.get(turn_id)
                if action == "pause":
                    if attempt.status != "running":
                        raise GatewayError("state_conflict", "Only a running attempt can be paused.", status_code=409)
                    paused = getattr(_repository(service), "pause_attempt", None)
                    if callable(paused):
                        paused_attempt = paused(attempt_id)
                    else:
                        _repository(service).pause_turn(turn_id, turn.progress_events)
                        _repository(service).set_attempt_status(attempt_id, "paused")
                        paused_attempt = _repository(service).get_attempt(attempt_id)
                    if paused_attempt is None or paused_attempt.status != "paused":
                        raise GatewayError("state_conflict", "The attempt completed before it could be paused.", status_code=409)
                    if pause_event is not None:
                        pause_event.set()
                    _publish_committed_events(request, service, turn_id, attempt_id)
                    return envelope(conversation_id=turn.conversation_id, turn_id=turn_id, attempt_id=attempt_id, status="paused", data={"status": "paused", "attemptId": paused_attempt.attempt_id if paused_attempt else attempt_id})
                if action == "resume":
                    if attempt.status not in {"paused", "error", "interrupted"}:
                        raise GatewayError("state_conflict", "Only a paused or failed attempt can resume.", status_code=409)
                    if attempt.status == "error" and not bool(getattr(turn.failure, "retryable", False)):
                        raise GatewayError(
                            "state_conflict",
                            "This failed attempt cannot resume from its checkpoint. Rewrite or submit a new turn instead.",
                            status_code=409,
                        )
                    reason = "manual_continue" if attempt.status == "paused" else "error_recovery"
                    next_number = attempt.attempt_number + 1
                    provisional = f"attempt_{turn_id}_{next_number:03d}"
                    try:
                        snapshot, restored = service.prepare_recovery(turn_id, attempt_id, provisional, reason=reason)
                    except Exception as exc:
                        raise GatewayError("recovery_unavailable", "The latest checkpoint cannot be restored.", status_code=409, details={"reason": str(exc)[:200]}) from exc
                    create_recovery = getattr(_repository(service), "create_recovery_attempt", None)
                    if not callable(create_recovery):
                        raise GatewayError("recovery_unavailable", "Checkpoint recovery is unavailable.", status_code=409)
                    try:
                        successor = create_recovery(
                            turn_id,
                            attempt_id,
                            profile_snapshot=attempt.profile_snapshot,
                            protocol_fingerprint=attempt.protocol_fingerprint,
                            resume_reason=reason,
                            checkpoint=snapshot.model_dump(mode="json"),
                        )
                    except ValueError as exc:
                        raise GatewayError("state_conflict", "Another recovery is already active for this turn.", status_code=409) from exc
                    _publish_committed_events(request, service, turn_id, successor.attempt_id)
                    return _launch_attempt(request, service, turn, successor, restored_context=restored, recovery_context={"reason": reason, "source_attempt_id": attempt_id, "target_attempt_id": successor.attempt_id})
                if action == "rewrite":
                    if turn.status not in {"paused", "failed", "interrupted", "completed"}:
                        raise GatewayError("state_conflict", "This turn cannot be rewritten while it is running.", status_code=409)
                    return _start_turn(request, turn.conversation_id, body.question, command_id=command_id, retry_of_turn_id=turn_id, hide_turn_id=turn_id)
                raise GatewayError("invalid_request", "Unknown lifecycle command.", status_code=422)

            return run_idempotent(request.app.state.events, command_id, action, turn_id, action_body)
        return handler

    @app.post("/api/v1/turns/{turn_id}/attempts/{attempt_id}/pause")
    async def pause_turn(turn_id: str, attempt_id: str, request: Request) -> dict[str, Any]:
        return await lifecycle("pause")(turn_id, attempt_id, request)

    @app.post("/api/v1/turns/{turn_id}/attempts/{attempt_id}/resume")
    async def resume_turn(turn_id: str, attempt_id: str, request: Request) -> dict[str, Any]:
        return await lifecycle("resume")(turn_id, attempt_id, request)

    @app.post("/api/v1/turns/{turn_id}/attempts/{attempt_id}/retry")
    async def retry_turn(turn_id: str, attempt_id: str, request: Request) -> dict[str, Any]:
        # Compatibility alias: legacy retry now resumes the same Turn.
        return await lifecycle("resume")(turn_id, attempt_id, request)

    @app.post("/api/v1/turns/{turn_id}/rewrite")
    async def rewrite_turn(turn_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        attempt = _latest_attempt(service, turn_id)
        if attempt is None:
            raise GatewayError("not_found", "The requested turn has no Attempt.", status_code=404)
        return await lifecycle("rewrite")(turn_id, attempt.attempt_id, request)

    @app.get("/api/v1/turns/{turn_id}/attempts/{attempt_id}/events")
    async def events(turn_id: str, attempt_id: str, request: Request, last_event_id: str | None = Query(default=None, alias="lastEventId")) -> StreamingResponse:
        service = _require_application(request)
        turn = _repository(service).get_turn(turn_id)
        attempt = _repository(service).get_attempt(attempt_id) if turn is not None else None
        if turn is None or attempt is None or attempt.turn_id != turn_id:
            raise GatewayError("not_found", "The requested attempt was not found.", status_code=404)
        after = 0
        requested = last_event_id or request.headers.get("last-event-id")
        if requested:
            after = next((int(item["seq"]) for item in request.app.state.events.replay(attempt_id) if item["id"] == requested), 0)

        async def stream() -> AsyncIterator[str]:
            async for item in request.app.state.events.stream(attempt_id, after_seq=after):
                yield _write_sse(item)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/v1/citations/{citation_id}/preview")
    def citation_preview(citation_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        value = evidence_preview(service, citation_id)
        if len(json.dumps(value, ensure_ascii=False)) > 5_000_000:
            raise GatewayError("evidence_too_large", "The evidence response exceeds the preview limit.", status_code=413)
        return envelope(status=value.get("status"), data=value)

    @app.get("/api/v1/citations/{citation_id}/pdf", response_class=Response)
    def citation_pdf(citation_id: str, request: Request) -> Response:
        service = _require_application(request)
        return Response(
            content=evidence_pdf(service, citation_id),
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'inline; filename="citation.pdf"',
                "Cache-Control": "private, max-age=60",
            },
        )

    @app.get("/api/v1/turns/{turn_id}/trace")
    def trace(turn_id: str, request: Request, kind: str | None = None) -> dict[str, Any]:
        service = _require_application(request)
        turn = _repository(service).get_turn(turn_id)
        if turn is None:
            raise GatewayError("not_found", "The requested turn was not found.", status_code=404)
        items = request.app.state.events.replay_turn(turn_id, kind=kind)
        latest = _latest_attempt(service, turn_id)
        return envelope(turn_id=turn_id, attempt_id=latest.attempt_id if latest else None, data={"items": items, "redacted": True})

    @app.post("/api/v1/turns/{turn_id}/trace/export")
    def trace_export(turn_id: str, request: Request) -> dict[str, Any]:
        service = _require_application(request)
        if _repository(service).get_turn(turn_id) is None:
            raise GatewayError("not_found", "The requested turn was not found.", status_code=404)
        output = Path(".local/agent-runs")
        output.mkdir(parents=True, exist_ok=True)
        target = output / f"trace-{turn_id}.json"
        events = request.app.state.events.replay_turn(turn_id)
        target.write_text(json.dumps({"turnId": turn_id, "events": events, "redacted": True}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return envelope(turn_id=turn_id, status="created", data={"fileName": target.name, "eventCount": len(events)})

    if frontend.is_dir() and (frontend / "index.html").is_file():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    else:
        @app.get("/", include_in_schema=False)
        def frontend_missing() -> HTMLResponse:
            return HTMLResponse("<h1>Agent workspace frontend is not built.</h1><p>Run scripts/build_agent_workspace.ps1.</p>", status_code=503)

    return app


__all__ = ["GatewayError", "create_app"]

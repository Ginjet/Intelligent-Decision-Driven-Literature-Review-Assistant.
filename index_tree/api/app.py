"""FastAPI application factory for the PageIndex backend."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
from typing import Any, AsyncIterator, Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse

from ..config import load_project_environment
from pageindex_environment import environment_scope

from index_tree.domain.errors import PageIndexError
from index_tree.runtime import Runtime

from .schemas import ErrorResponseSchema

_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ASSET_ID_RE = re.compile(r"^asset-[0-9a-f]{64}$")
_PRIVATE_DETAIL_VALUE_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|(?:^|\s)/[^\s]*|\\\\|file://|"
    r"sk-(?:proj-)?[A-Za-z0-9_-]+|bearer\s+\S+|eyJ[A-Za-z0-9_-]+\.|"
    r"secret|credential|password|token|api[_-]?key)",
    re.IGNORECASE,
)
_PUBLIC_ERROR_CODES = frozenset(
    {
        "asset_unavailable",
        "bm25_unavailable",
        "bm25_union_failed",
        "bm25_union_query_failed",
        "bm25_union_unavailable",
        "catalog_contract_violation",
        "catalog_evidence_mismatch",
        "catalog_identity_mismatch",
        "catalog_revision_mismatch",
        "catalog_type_mismatch",
        "catalog_unavailable",
        "document_parse_failed",
        "document_update_failed",
        "duplicate_document",
        "evidence_unavailable",
        "fusion_unavailable",
        "index_update_failed",
        "invalid_bm25_union_levels",
        "invalid_bm25_union_mode",
        "invalid_cursor",
        "invalid_include",
        "invalid_limit",
        "invalid_reference",
        "invalid_request",
        "invalid_token_budget",
        "line_range_unavailable",
        "page_unavailable",
        "render_unavailable",
        "reranker_failed",
        "reranker_unavailable",
        "search_contract_violation",
        "search_unavailable",
        "semantic_query_failed",
        "semantic_unavailable",
        "service_contract_violation",
        "service_unavailable",
        "stale_revision",
        "unknown_doc_ids",
        "unknown_document",
        "unknown_node",
        "unsupported_sidecar_schema",
    }
)
_PUBLIC_ERROR_ALIASES = {"no_search_backend": "search_unavailable"}
_SAFE_DETAIL_KEYS = frozenset(
    {
        "asset_id",
        "current_revision",
        "doc_id",
        "end_line",
        "input_index",
        "node_id",
        "page_count",
        "physical_page",
        "requested_revision",
        "start_line",
    }
)
_INVALID_CODES = frozenset(
    {
        "invalid_request",
        "invalid_reference",
        "invalid_cursor",
        "invalid_limit",
        "invalid_token_budget",
        "invalid_include",
        "document_parse_failed",
    }
)
_NOT_FOUND_CODES = frozenset(
    {
        "unknown_document",
        "unknown_doc_ids",
        "unknown_node",
        "line_range_unavailable",
        "page_unavailable",
        "asset_unavailable",
        "render_unavailable",
    }
)
_CONFLICT_CODES = frozenset({"duplicate_document", "stale_revision"})
_RETRYABLE_FAILURE_CODES = frozenset(
    {
        "bm25_union_failed",
        "bm25_union_query_failed",
        "reranker_failed",
        "semantic_query_failed",
    }
)


def error_status(code: str) -> int:
    """Map stable domain codes to the public HTTP status contract."""

    if code in _INVALID_CODES or code.startswith("invalid_"):
        return 422
    if code in _NOT_FOUND_CODES:
        return 404
    if code in _CONFLICT_CODES:
        return 409
    if (
        code == "service_unavailable"
        or code.endswith("_unavailable")
        or code in _RETRYABLE_FAILURE_CODES
        or code in {"document_update_failed", "index_update_failed"}
    ):
        return 503
    return 500


def _safe_message(error: PageIndexError, status_code: int) -> str:
    if error.code == "unknown_document":
        return "The requested document was not found."
    if error.code == "unknown_node":
        return "The requested node was not found."
    if error.code == "stale_revision":
        return "The reference does not match the active document revision."
    if status_code == 422:
        return "Request validation failed."
    if status_code == 404:
        return "The requested resource was not found."
    if status_code == 409:
        return "The reference does not match the active document revision."
    if status_code == 503:
        return "The requested backend service is unavailable."
    return "The backend could not complete the request."


def _safe_details(details: Mapping[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in dict(details or {}).items():
        if key not in _SAFE_DETAIL_KEYS:
            continue
        if key in {"input_index", "page_count"}:
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = value
            continue
        if key in {"physical_page", "start_line", "end_line"}:
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                result[key] = value
            continue
        if not isinstance(value, str):
            continue
        normalized = value.strip()
        if _PRIVATE_DETAIL_VALUE_RE.search(normalized):
            continue
        if key == "doc_id" and _DOC_ID_RE.fullmatch(normalized):
            result[key] = normalized
        elif key == "node_id" and _NODE_ID_RE.fullmatch(normalized):
            result[key] = normalized
        elif key in {
            "requested_revision",
            "current_revision",
        } and _REVISION_RE.fullmatch(normalized):
            result[key] = normalized
        elif key == "asset_id" and _ASSET_ID_RE.fullmatch(normalized):
            result[key] = normalized
    return result


def error_response(error: PageIndexError) -> tuple[int, dict[str, Any]]:
    """Build a path- and secret-safe transport error payload."""

    candidate_code = _PUBLIC_ERROR_ALIASES.get(error.code, error.code)
    code = candidate_code if candidate_code in _PUBLIC_ERROR_CODES else "internal_error"
    status_code = error_status(code)
    return status_code, {
        "error": {
            "code": code,
            "message": _safe_message(error, status_code),
            "details": _safe_details(error.details),
        }
    }


def _workspace_from_environment(environment: Mapping[str, str] | None = None) -> Path:
    values = load_project_environment() if environment is None else environment
    value = values.get("PAGEINDEX_WORKSPACE", "workspace").strip()
    if not value:
        value = "workspace"
    return Path(value)


def create_app(runtime: Runtime | None = None) -> FastAPI:
    """Create one HTTP app bound to one shared Runtime instance."""

    owns_runtime = runtime is None
    if runtime is None:
        environment = load_project_environment()
        active_runtime = Runtime(
            _workspace_from_environment(environment),
            environment=environment,
        )
    else:
        active_runtime = runtime

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        with environment_scope(active_runtime.environment):
            try:
                active_runtime.preflight()
                yield
            finally:
                if owns_runtime:
                    active_runtime.close()

    app = FastAPI(
        title="PageIndex Backend",
        version="0.1.0",
        lifespan=lifespan,
        responses={
            404: {
                "model": ErrorResponseSchema,
                "description": "Requested identity was not found.",
            },
            409: {
                "model": ErrorResponseSchema,
                "description": "The supplied revision conflicts with the active state.",
            },
            422: {
                "model": ErrorResponseSchema,
                "description": "The request violates the public API contract.",
            },
            500: {
                "model": ErrorResponseSchema,
                "description": "A backend service violated its public contract.",
            },
            503: {
                "model": ErrorResponseSchema,
                "description": "A required backend service is unavailable.",
            },
        },
    )
    app.state.runtime = active_runtime

    @app.middleware("http")
    async def bind_runtime_environment(request: Request, call_next):
        with environment_scope(active_runtime.environment):
            return await call_next(request)

    # Delay route imports until factory execution so route serializers can
    # reuse the transport-safe error projector without a module cycle.
    from .agent_routes import router as agent_router
    from .document_routes import router as document_router

    @app.exception_handler(PageIndexError)
    async def handle_pageindex_error(
        _request: Request, error: PageIndexError
    ) -> JSONResponse:
        status_code, payload = error_response(error)
        return JSONResponse(status_code=status_code, content=payload)

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(
        _request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "Request validation failed.",
                    "details": {},
                }
            },
        )

    @app.exception_handler(ResponseValidationError)
    async def handle_response_validation(
        _request: Request, _error: ResponseValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "service_contract_violation",
                    "message": "The backend service returned an invalid response.",
                    "details": {},
                }
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request, _error: Exception
    ) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "The backend could not complete the request.",
                    "details": {},
                }
            },
        )

    app.include_router(document_router)
    app.include_router(agent_router)
    return app


def main() -> None:
    """Run the backend with the same factory used by the documented CLI."""

    import uvicorn

    host = os.environ.get("PAGEINDEX_HOST", "127.0.0.1")
    raw_port = os.environ.get("PAGEINDEX_PORT", "8000")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError("PAGEINDEX_PORT must be an integer") from exc
    uvicorn.run(
        "index_tree.api.app:create_app",
        factory=True,
        host=host,
        port=port,
    )


__all__ = ["create_app", "error_response", "error_status", "main"]

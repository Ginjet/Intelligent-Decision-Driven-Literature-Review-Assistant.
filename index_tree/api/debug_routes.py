"""Local-only session inspection routes for backend debugging."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request


router = APIRouter(prefix="/debug/sessions", tags=["debug"])


def _store(request: Request) -> Any:
    return request.app.state.session_store


@router.get("")
def list_sessions(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    return {"sessions": _store(request).list_sessions(limit=limit)}


@router.get("/{session_id}")
def get_session(session_id: str, request: Request) -> dict[str, Any]:
    result = _store(request).get_session(session_id)
    if result is None:
        return {"session": None, "events": []}
    return result


__all__ = ["router"]

"""HTTP routes for synchronous document management."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile, status
from starlette.concurrency import run_in_threadpool

from index_tree.domain.errors import PageIndexError
from index_tree.domain.models import UploadedDocument
from index_tree.services.document_service import DocumentMutationResult

from .schemas import DocumentListResponseSchema, DocumentMutationResponseSchema


router = APIRouter()

_MUTATION_FIELDS = (
    "action",
    "doc_id",
    "document_revision",
    "document_type",
    "doc_name",
    "changed",
    "previous_revision",
)


def _unavailable(service_name: str) -> PageIndexError:
    return PageIndexError(
        "service_unavailable",
        f"{service_name.capitalize()} service is unavailable.",
    )


def _service(request: Request, service_name: str, *methods: str) -> object:
    runtime = getattr(request.app.state, "runtime", None)
    service = getattr(runtime, service_name, None)
    if service is None or any(
        not callable(getattr(service, method, None)) for method in methods
    ):
        raise _unavailable(service_name)
    return service


def _uploaded_document(file: UploadFile, content: bytes) -> UploadedDocument:
    filename = file.filename
    if not isinstance(filename, str) or not filename.strip() or not content:
        raise PageIndexError(
            "invalid_request",
            "Uploaded file must have a filename and non-empty content.",
        )
    # Browsers normally send a basename, but stripping both separators also
    # handles older clients that submit a local path.
    safe_filename = filename.strip().replace("\\", "/").rsplit("/", 1)[-1]
    try:
        return UploadedDocument(filename=safe_filename, content=content)
    except (TypeError, ValueError) as exc:
        raise PageIndexError(
            "invalid_request",
            "Uploaded file must have a filename and non-empty content.",
        ) from exc


def _mutation_response(result: object) -> dict[str, Any]:
    if isinstance(result, DocumentMutationResult):
        return {field: getattr(result, field) for field in _MUTATION_FIELDS}
    if isinstance(result, Mapping) and all(
        field in result for field in _MUTATION_FIELDS
    ):
        return {field: result[field] for field in _MUTATION_FIELDS}
    raise PageIndexError(
        "service_contract_violation",
        "Document service returned an invalid result.",
    )


@router.post(
    "/documents",
    status_code=status.HTTP_201_CREATED,
    response_model=DocumentMutationResponseSchema,
    response_model_exclude_unset=True,
)
async def add_document(
    request: Request,
    file: Annotated[UploadFile, File()],
    mode: Annotated[str, Form()] = "auto",
) -> dict[str, Any]:
    document_service = _service(request, "document", "add")
    upload = _uploaded_document(file, await file.read())
    result = await run_in_threadpool(document_service.add, upload, mode=mode)
    return _mutation_response(result)


@router.put(
    "/documents/{doc_id}",
    response_model=DocumentMutationResponseSchema,
    response_model_exclude_unset=True,
)
async def update_document(
    doc_id: str,
    request: Request,
    file: Annotated[UploadFile, File()],
    mode: Annotated[str, Form()] = "auto",
) -> dict[str, Any]:
    document_service = _service(request, "document", "update")
    upload = _uploaded_document(file, await file.read())
    result = await run_in_threadpool(
        document_service.update,
        doc_id,
        upload,
        mode=mode,
    )
    return _mutation_response(result)


@router.delete(
    "/documents/{doc_id}",
    response_model=DocumentMutationResponseSchema,
    response_model_exclude_unset=True,
)
def delete_document(doc_id: str, request: Request) -> dict[str, Any]:
    document_service = _service(request, "document", "delete")
    return _mutation_response(document_service.delete(doc_id))


@router.get(
    "/documents",
    response_model=DocumentListResponseSchema,
    response_model_exclude_unset=True,
)
def list_documents(
    request: Request,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    catalog_service = _service(
        request,
        "catalog",
        "list_document_descriptors",
    )
    listing = catalog_service.list_document_descriptors(cursor=cursor, limit=limit)
    if not isinstance(listing, Mapping) or not isinstance(
        listing.get("documents"), list
    ):
        raise PageIndexError(
            "service_contract_violation",
            "Catalog service returned an invalid document listing.",
        )
    return dict(listing)


__all__ = ["router"]

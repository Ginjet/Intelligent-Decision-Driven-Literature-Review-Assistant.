"""Agent-facing retrieval, navigation, and evidence HTTP routes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from index_tree.domain.candidates import SearchResult
from index_tree.domain.errors import PageIndexError
from index_tree.domain.models import BatchResult
from index_tree.domain.refs import (
    DocumentRef,
    ExtractedAssetRef,
    LineRangeRef,
    NodeRef,
    PageRef,
)

from .app import error_response
from .schemas import (
    AgentDocumentListResponseSchema,
    DocumentDescriptorBatchResponseSchema,
    DocumentDescriptorsRequest,
    DocumentTreeRequest,
    DocumentTreeResponseSchema,
    ExtractedAssetsBatchResponseSchema,
    ExtractedAssetsRequest,
    LineRangesBatchResponseSchema,
    LineRangesRequest,
    NodeDescriptorBatchResponseSchema,
    NodeDescriptorsRequest,
    NodeEvidenceBatchResponseSchema,
    NodeEvidenceRefsRequest,
    NodeGuideRequest,
    NodeGuideResponseSchema,
    ParsedPagesBatchResponseSchema,
    ParsedPagesRequest,
    RenderedPagesBatchResponseSchema,
    RenderedPagesRequest,
    RootNodesRequest,
    RootNodesResponseSchema,
    SearchRequestSchema,
    SearchResultResponseSchema,
)


router = APIRouter(prefix="/agent")

BatchReference = DocumentRef | NodeRef | LineRangeRef | PageRef | ExtractedAssetRef


def _service(request: Request, name: str, *methods: str) -> Any:
    runtime = getattr(request.app.state, "runtime", None)
    service = None if runtime is None else getattr(runtime, name, None)
    if service is None or any(
        not callable(getattr(service, method, None)) for method in methods
    ):
        raise PageIndexError(
            "service_unavailable",
            f"The {name} service is unavailable.",
            {"service": name},
        )
    return service


def _batch_contract_violation() -> PageIndexError:
    return PageIndexError(
        "service_contract_violation",
        "The requested Agent service returned an invalid batch result.",
    )


def _batch_response(
    results: object,
    refs: list[BatchReference],
    *,
    identity_field: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    if isinstance(results, (str, bytes, bytearray)):
        raise _batch_contract_violation()
    try:
        values = list(results)
    except TypeError as exc:
        raise _batch_contract_violation() from exc
    if len(values) != len(refs):
        raise _batch_contract_violation()

    serialized: list[dict[str, Any]] = []
    for expected_index, (item, ref) in enumerate(zip(values, refs, strict=True)):
        if not isinstance(item, BatchResult) or item.input_index != expected_index:
            raise _batch_contract_violation()
        if item.error is not None:
            _status_code, payload = error_response(item.error)
            details = dict(payload["error"]["details"])
            details["input_index"] = expected_index
            serialized.append(
                {
                    "input_index": expected_index,
                    "error": {**payload["error"], "details": details},
                }
            )
            continue

        item_payload = item.to_dict()
        value = item_payload.get("value")
        if not isinstance(value, Mapping):
            raise _batch_contract_violation()
        identity = value if identity_field is None else value.get(identity_field)
        if not isinstance(identity, Mapping):
            raise _batch_contract_violation()
        expected_identity = ref.to_dict()
        if any(
            identity.get(key) != expected for key, expected in expected_identity.items()
        ):
            raise _batch_contract_violation()
        if identity_field is not None and set(identity) != set(expected_identity):
            raise _batch_contract_violation()
        serialized.append({"input_index": expected_index, "value": dict(value)})
    return {"results": serialized}


@router.post(
    "/search",
    response_model=SearchResultResponseSchema,
    response_model_exclude_unset=True,
)
def search(body: SearchRequestSchema, request: Request) -> dict[str, Any]:
    result = _service(request, "retrieval", "search").search(body.to_domain())
    if not isinstance(result, SearchResult):
        raise PageIndexError(
            "service_contract_violation",
            "Retrieval service returned an invalid search result.",
        )
    payload = result.to_dict()
    payload["warnings"] = [
        error_response(warning)[1]["error"] for warning in result.warnings
    ]
    return payload


@router.get(
    "/documents",
    response_model=AgentDocumentListResponseSchema,
    response_model_exclude_unset=True,
)
def list_documents(
    request: Request,
    cursor: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    return _service(request, "catalog", "list_document_refs").list_document_refs(
        cursor=cursor,
        limit=limit,
    )


@router.get("/documents/{doc_id}/source", response_class=Response)
def document_source(
    doc_id: str,
    document_revision: str,
    request: Request,
) -> Response:
    source = _service(request, "evidence", "get_document_source").get_document_source(
        {"doc_id": doc_id, "document_revision": document_revision}
    )
    return Response(
        content=source,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="document.pdf"',
            "Cache-Control": "private, max-age=60",
        },
    )


@router.post(
    "/documents/descriptors",
    response_model=DocumentDescriptorBatchResponseSchema,
    response_model_exclude_unset=True,
)
def document_descriptors(
    body: DocumentDescriptorsRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.document_refs]
    results = _service(
        request, "catalog", "get_document_descriptors"
    ).get_document_descriptors(refs)
    return _batch_response(results, refs)


@router.post(
    "/nodes/descriptors",
    response_model=NodeDescriptorBatchResponseSchema,
    response_model_exclude_unset=True,
)
def node_descriptors(
    body: NodeDescriptorsRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.node_refs]
    results = _service(request, "catalog", "get_node_descriptors").get_node_descriptors(
        refs
    )
    return _batch_response(results, refs)


@router.post(
    "/tree/roots",
    response_model=RootNodesResponseSchema,
    response_model_exclude_unset=True,
)
def root_nodes(body: RootNodesRequest, request: Request) -> dict[str, Any]:
    return _service(request, "catalog", "list_root_nodes").list_root_nodes(
        body.document_ref.to_domain(),
        cursor=body.cursor,
        limit=body.limit,
    )


@router.post(
    "/tree/node-guide",
    response_model=NodeGuideResponseSchema,
    response_model_exclude_unset=True,
)
def node_guide(body: NodeGuideRequest, request: Request) -> dict[str, Any]:
    node_ref = body.node_ref.to_domain()
    result = _service(request, "catalog", "get_node_guide").get_node_guide(
        node_ref,
        cursor=body.cursor,
        limit=body.limit,
    )
    current = result.get("node") if isinstance(result, Mapping) else None
    if (
        not isinstance(current, Mapping)
        or result.get("doc_id") != node_ref.doc_id
        or result.get("document_revision") != node_ref.document_revision
        or current.get("node_id") != node_ref.node_id
    ):
        raise PageIndexError(
            "service_contract_violation",
            "Catalog service returned an invalid node guide.",
        )
    return dict(result)


@router.post(
    "/tree",
    response_model=DocumentTreeResponseSchema,
    response_model_exclude_unset=True,
)
def document_tree(body: DocumentTreeRequest, request: Request) -> dict[str, Any]:
    return _service(request, "catalog", "get_document_tree").get_document_tree(
        body.document_ref.to_domain(),
        body.token_budget,
    )


@router.post(
    "/evidence/refs",
    response_model=NodeEvidenceBatchResponseSchema,
    response_model_exclude_unset=True,
)
def evidence_refs(
    body: NodeEvidenceRefsRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.node_refs]
    results = _service(
        request, "evidence", "get_node_evidence_refs"
    ).get_node_evidence_refs(refs)
    return _batch_response(results, refs)


@router.post(
    "/evidence/lines",
    response_model=LineRangesBatchResponseSchema,
    response_model_exclude_unset=True,
)
def line_ranges(
    body: LineRangesRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.line_range_refs]
    results = _service(request, "evidence", "get_line_ranges").get_line_ranges(refs)
    return _batch_response(results, refs, identity_field="line_range_ref")


@router.post(
    "/evidence/pages",
    response_model=ParsedPagesBatchResponseSchema,
    response_model_exclude_unset=True,
)
def parsed_pages(
    body: ParsedPagesRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.page_refs]
    results = _service(request, "evidence", "get_parsed_pages").get_parsed_pages(
        refs,
        include=body.include,
    )
    return _batch_response(results, refs, identity_field="page_ref")


@router.post(
    "/evidence/assets",
    response_model=ExtractedAssetsBatchResponseSchema,
    response_model_exclude_unset=True,
)
def extracted_assets(
    body: ExtractedAssetsRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.asset_refs]
    results = _service(
        request, "evidence", "get_extracted_assets"
    ).get_extracted_assets(refs)
    return _batch_response(results, refs, identity_field="asset_ref")


@router.post(
    "/evidence/rendered-pages",
    response_model=RenderedPagesBatchResponseSchema,
    response_model_exclude_unset=True,
)
def rendered_pages(
    body: RenderedPagesRequest,
    request: Request,
) -> dict[str, list[dict[str, Any]]]:
    refs = [ref.to_domain() for ref in body.page_refs]
    results = _service(request, "evidence", "get_rendered_pages").get_rendered_pages(
        refs
    )
    return _batch_response(results, refs, identity_field="page_ref")


__all__ = ["router"]

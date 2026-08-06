"""Revision-bound citation preview proxy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..domain import CitationSnapshot


class EvidenceGatewayError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _unwrap(value: Mapping[str, Any]) -> dict[str, Any]:
    error = value.get("error")
    if isinstance(error, Mapping):
        raise EvidenceGatewayError(
            str(error.get("code", "evidence_unavailable")),
            str(error.get("message", "The evidence is unavailable.")),
            status_code=503,
        )
    nested = value.get("value")
    return dict(nested) if isinstance(nested, Mapping) else dict(value)


def _citation(application: Any, citation_id: str) -> CitationSnapshot:
    for conversation in application.list_conversations():
        _turns, messages = application.history(conversation.conversation_id)
        for message in messages:
            for citation in message.citations:
                if citation.citation_id == citation_id:
                    return citation
    raise EvidenceGatewayError("unknown_citation", "The requested citation was not found.", status_code=404)


def preview(application: Any, citation_id: str) -> dict[str, Any]:
    citation = _citation(application, citation_id)
    refs = application.management.list_document_refs()
    current_revision = next(
        (item.get("document_revision") for item in refs if item.get("doc_id") == citation.doc_id),
        None,
    )
    if current_revision is None:
        return {
            "citation": _citation_payload(citation),
            "availability": "deleted",
            "status": "deleted",
            "message": "The cited document has been deleted.",
        }
    if current_revision != citation.document_revision:
        return {
            "citation": _citation_payload(citation),
            "availability": "stale",
            "status": "stale",
            "message": "The document has changed since this answer was created.",
        }
    research = getattr(application, "research_view", None) or getattr(application, "research", None)
    if research is None:
        raise EvidenceGatewayError("evidence_unavailable", "The evidence service is unavailable.", status_code=503)
    base = {"doc_id": citation.doc_id, "document_revision": citation.document_revision}
    if citation.source_kind == "markdown_lines":
        result = research.evidence_lines([
            {**base, "start_line": citation.start_line, "end_line": citation.end_line}
        ])[0]
        return {"citation": _citation_payload(citation), "status": "current", "source": _unwrap(result)}
    if citation.source_kind == "pdf_page":
        result = research.parsed_pages([{**base, "physical_page": citation.physical_page}])[0]
        return {"citation": _citation_payload(citation), "status": "current", "source": _unwrap(result)}
    if citation.source_kind == "rendered_page":
        result = research.rendered_pages([{**base, "physical_page": citation.physical_page}])[0]
        return {"citation": _citation_payload(citation), "status": "current", "source": _unwrap(result)}
    result = research.extracted_assets([{**base, "asset_id": citation.asset_id}])[0]
    return {"citation": _citation_payload(citation), "status": "current", "source": _unwrap(result)}


def _citation_payload(value: CitationSnapshot) -> dict[str, Any]:
    return {
        "citationId": value.citation_id,
        "docId": value.doc_id,
        "documentRevision": value.document_revision,
        "documentName": value.document_name,
        "sourceKind": value.source_kind,
        "physicalPage": value.physical_page,
        "startLine": value.start_line,
        "endLine": value.end_line,
        "assetId": value.asset_id,
        "availability": value.availability,
    }


__all__ = ["EvidenceGatewayError", "preview"]

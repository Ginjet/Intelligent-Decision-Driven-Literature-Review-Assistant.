"""HTTP-only PageIndex adapter with management and research capability views."""

from __future__ import annotations

import mimetypes
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..domain import DocumentSummary, PublicFailure
from ..trace import bind_backend_trace, current_backend_trace


class _DTO(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _DocumentRef(_DTO):
    doc_id: str = Field(min_length=1)
    document_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class _DocumentDescriptor(_DocumentRef):
    document_type: str
    doc_name: str = Field(min_length=1)
    doc_description: str = ""
    page_count: int | None = Field(default=None, ge=0)
    line_count: int | None = Field(default=None, ge=0)


class PageIndexHTTPError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.code = code
        self.public_message = message
        self.status_code = status_code
        self.retryable = retryable


def _failure_for_error(error: PageIndexHTTPError) -> PublicFailure:
    code = error.code if error.code in {"pageindex_unavailable", "stale_revision", "internal_error"} else "pageindex_unavailable"
    return PublicFailure(failure_code=code, retryable=error.retryable, public_message=error.public_message)


def _summary(value: Mapping[str, Any]) -> DocumentSummary:
    try:
        return DocumentSummary.model_validate(value)
    except ValidationError as exc:
        raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document descriptor.", retryable=False) from exc


class PageIndexHTTPClient:
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 30,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout_seconds)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def management_view(self) -> "PageIndexManagementHTTPView":
        return PageIndexManagementHTTPView(self)

    def research_view(self) -> "PageIndexResearchHTTPView":
        return PageIndexResearchHTTPView(self)

    def _request(self, method: str, path: str, **kwargs: Any) -> Mapping[str, Any]:
        trace = current_backend_trace()
        if trace is not None:
            headers = dict(kwargs.pop("headers", {}) or {})
            headers.setdefault("X-PageIndex-Session-ID", trace[0])
            headers.setdefault("X-PageIndex-Turn-ID", trace[1])
            kwargs["headers"] = headers
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise PageIndexHTTPError("pageindex_unavailable", "PageIndex request timed out.") from exc
        except httpx.HTTPError as exc:
            raise PageIndexHTTPError("pageindex_unavailable", "PageIndex is unavailable.") from exc
        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            raise PageIndexHTTPError("internal_error", "PageIndex returned invalid JSON.", status_code=response.status_code, retryable=False) from exc
        if response.status_code >= 400:
            error = payload.get("error") if isinstance(payload, Mapping) else None
            code = error.get("code") if isinstance(error, Mapping) else "pageindex_unavailable"
            message = error.get("message") if isinstance(error, Mapping) else "PageIndex request failed."
            if not isinstance(code, str):
                code = "pageindex_unavailable"
            if not isinstance(message, str):
                message = "PageIndex request failed."
            raise PageIndexHTTPError(code, message, status_code=response.status_code, retryable=code != "stale_revision")
        if not isinstance(payload, Mapping):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid response.", status_code=response.status_code, retryable=False)
        return payload

    def _request_bytes(self, method: str, path: str, **kwargs: Any) -> bytes:
        trace = current_backend_trace()
        if trace is not None:
            headers = dict(kwargs.pop("headers", {}) or {})
            headers.setdefault("X-PageIndex-Session-ID", trace[0])
            headers.setdefault("X-PageIndex-Turn-ID", trace[1])
            kwargs["headers"] = headers
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise PageIndexHTTPError("pageindex_unavailable", "PageIndex request timed out.") from exc
        except httpx.HTTPError as exc:
            raise PageIndexHTTPError("pageindex_unavailable", "PageIndex is unavailable.") from exc
        if response.status_code >= 400:
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = {}
            error = payload.get("error") if isinstance(payload, Mapping) else None
            code = error.get("code") if isinstance(error, Mapping) else "pageindex_unavailable"
            message = error.get("message") if isinstance(error, Mapping) else "PageIndex request failed."
            raise PageIndexHTTPError(
                str(code),
                str(message),
                status_code=response.status_code,
                retryable=str(code) != "stale_revision",
            )
        return response.content

    def _batch(self, path: str, body: Mapping[str, Any], *, identity_key: str | None = None) -> list[Mapping[str, Any]]:
        payload = self._request("POST", path, json=dict(body))
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid batch response.", retryable=False)
        expected = next((value for value in body.values() if isinstance(value, list)), None)
        if expected is None or len(raw_results) != len(expected):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an incomplete batch response.", retryable=False)
        values: dict[int, Mapping[str, Any]] = {}
        for item in raw_results:
            if not isinstance(item, Mapping):
                raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid batch item.", retryable=False)
            input_index = item.get("input_index")
            if not isinstance(input_index, int) or input_index < 0 or input_index >= len(expected) or input_index in values:
                raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid batch index.", retryable=False)
            error = item.get("error")
            if error is not None:
                if not isinstance(error, Mapping):
                    raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid error item.", retryable=False)
                code = error.get("code", "pageindex_unavailable")
                message = error.get("message", "PageIndex could not resolve the reference.")
                if code == "stale_revision":
                    raise PageIndexHTTPError("stale_revision", str(message), retryable=False)
                values[input_index] = {
                    "input_index": input_index,
                    "error": {
                        "code": str(code)[:80],
                        "message": str(message)[:500],
                        "retryable": bool(error.get("retryable", True)),
                        "details": dict(error.get("details", {})) if isinstance(error.get("details"), Mapping) else {},
                    },
                }
                continue
            value = item.get("value")
            if not isinstance(value, Mapping):
                raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid batch value.", retryable=False)
            if identity_key is not None and not isinstance(value.get(identity_key), Mapping):
                raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid reference value.", retryable=False)
            values[input_index] = {"input_index": input_index, "value": dict(value)}
        if len(values) != len(expected):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an incomplete batch response.", retryable=False)
        return [values[index] for index in range(len(expected))]

    def list_documents(self) -> list[DocumentSummary]:
        payload = self._request("GET", "/documents", params={"limit": 1000})
        raw = payload.get("documents")
        if not isinstance(raw, list):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document list.", retryable=False)
        if any(not isinstance(item, Mapping) for item in raw):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document descriptor.", retryable=False)
        return [_summary(item) for item in raw]

    def list_document_refs(self) -> list[dict[str, str]]:
        payload = self._request("GET", "/agent/documents", params={"limit": 1000})
        raw = payload.get("documents")
        if not isinstance(raw, list):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document ref list.", retryable=False)
        try:
            return [_DocumentRef.model_validate(item).model_dump() for item in raw]
        except ValidationError as exc:
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document ref.", retryable=False) from exc

    def descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[DocumentSummary]:
        values = self._batch("/agent/documents/descriptors", {"document_refs": list(refs)})
        summaries: list[DocumentSummary] = []
        for item in values:
            error = item.get("error")
            if isinstance(error, Mapping):
                raise PageIndexHTTPError(str(error.get("code", "pageindex_unavailable")), str(error.get("message", "PageIndex could not resolve the reference.")), retryable=bool(error.get("retryable", True)))
            value = item.get("value")
            if not isinstance(value, Mapping):
                raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid document descriptor.", retryable=False)
            summaries.append(_summary(value))
        return summaries

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self._mutate("POST", "/documents", filename, content, mode)

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self._mutate("PUT", f"/documents/{doc_id}", filename, content, mode)

    def _mutate(self, method: str, path: str, filename: str, content: bytes, mode: str) -> DocumentSummary:
        media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        payload = self._request(method, path, files={"file": (filename, content, media_type)}, data={"mode": mode})
        try:
            doc_id = str(payload["doc_id"])
            revision = str(payload["document_revision"])
            document_type = str(payload["document_type"])
            doc_name = str(payload["doc_name"])
        except (KeyError, TypeError) as exc:
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid mutation response.", retryable=False) from exc
        return DocumentSummary(doc_id=doc_id, document_revision=revision, document_type=document_type, doc_name=doc_name)

    def delete_document(self, doc_id: str) -> Mapping[str, Any]:
        return self._request("DELETE", f"/documents/{doc_id}")

    def document_source(self, ref: Mapping[str, str]) -> bytes:
        doc_id = str(ref["doc_id"])
        revision = str(ref["document_revision"])
        return self._request_bytes(
            "GET",
            f"/agent/documents/{doc_id}/source",
            params={"document_revision": revision},
        )

    def search(
        self,
        bm25_query: str,
        semantic_query: str,
        doc_ids: Sequence[str],
        *,
        levels: Sequence[str] | None = None,
    ) -> Mapping[str, Any]:
        if not doc_ids:
            raise ValueError("search requires a non-empty scope")
        payload = self._request(
            "POST",
            "/agent/search",
            json={
                "bm25_query": bm25_query,
                "semantic_query": semantic_query,
                "levels": list(levels or ("document", "section", "node")),
                "doc_ids": list(doc_ids),
            },
        )
        if not isinstance(payload.get("node_hits"), list) or not isinstance(payload.get("document_hits"), list):
            raise PageIndexHTTPError("internal_error", "PageIndex returned an invalid search response.", retryable=False)
        return payload

    def document_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/documents/descriptors", {"document_refs": list(refs)})

    def node_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/nodes/descriptors", {"node_refs": list(refs)})

    def tree_roots(self, document_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]:
        return self._request("POST", "/agent/tree/roots", json={"document_ref": dict(document_ref), "cursor": cursor, "limit": limit})

    def node_guide(self, node_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]:
        return self._request("POST", "/agent/tree/node-guide", json={"node_ref": dict(node_ref), "cursor": cursor, "limit": limit})

    def document_tree(self, document_ref: Mapping[str, str], token_budget: int) -> Mapping[str, Any]:
        return self._request("POST", "/agent/tree", json={"document_ref": dict(document_ref), "token_budget": token_budget})

    def evidence_refs(self, node_refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/evidence/refs", {"node_refs": list(node_refs)})

    def evidence_lines(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/evidence/lines", {"line_range_refs": list(refs)}, identity_key="line_range_ref")

    def parsed_pages(self, refs: Sequence[Mapping[str, Any]], include: Sequence[str] = ("text", "blocks", "assets")) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/evidence/pages", {"page_refs": list(refs), "include": list(include)}, identity_key="page_ref")

    def rendered_pages(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/evidence/rendered-pages", {"page_refs": list(refs)}, identity_key="page_ref")

    def extracted_assets(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._batch("/agent/evidence/assets", {"asset_refs": list(refs)}, identity_key="asset_ref")

class PageIndexManagementHTTPView:
    def __init__(self, client: PageIndexHTTPClient):
        self._client = client

    def list_documents(self) -> list[DocumentSummary]:
        return self._client.list_documents()

    def list_document_refs(self) -> list[dict[str, str]]:
        return self._client.list_document_refs()

    def descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[DocumentSummary]:
        return self._client.descriptors(refs)

    def upload_document(self, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self._client.upload_document(filename, content, mode)

    def replace_document(self, doc_id: str, filename: str, content: bytes, mode: str = "auto") -> DocumentSummary:
        return self._client.replace_document(doc_id, filename, content, mode)

    def delete_document(self, doc_id: str) -> Mapping[str, Any]:
        return self._client.delete_document(doc_id)

    def close(self) -> None:
        self._client.close()


class PageIndexResearchHTTPView:
    def __init__(self, client: PageIndexHTTPClient):
        self._client = client

    def search(
        self,
        bm25_query: str,
        semantic_query: str,
        doc_ids: Sequence[str],
        *,
        levels: Sequence[str] | None = None,
    ) -> Mapping[str, Any]:
        return self._client.search(
            bm25_query,
            semantic_query,
            doc_ids,
            levels=levels,
        )

    def document_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.document_descriptors(refs)

    def node_descriptors(self, refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.node_descriptors(refs)

    def tree_roots(self, document_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]:
        return self._client.tree_roots(document_ref, cursor=cursor, limit=limit)

    def node_guide(self, node_ref: Mapping[str, str], *, cursor: str | None = None, limit: int = 50) -> Mapping[str, Any]:
        return self._client.node_guide(node_ref, cursor=cursor, limit=limit)

    def document_tree(self, document_ref: Mapping[str, str], token_budget: int) -> Mapping[str, Any]:
        return self._client.document_tree(document_ref, token_budget)

    def evidence_refs(self, node_refs: Sequence[Mapping[str, str]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.evidence_refs(node_refs)

    def evidence_lines(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.evidence_lines(refs)

    def parsed_pages(self, refs: Sequence[Mapping[str, Any]], include: Sequence[str] = ("text", "blocks", "assets")) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.parsed_pages(refs, include)

    def rendered_pages(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.rendered_pages(refs)

    def extracted_assets(self, refs: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any] | PublicFailure]:
        return self._client.extracted_assets(refs)

    def document_source(self, ref: Mapping[str, str]) -> bytes:
        return self._client.document_source(ref)


__all__ = [
    "bind_backend_trace",
    "PageIndexHTTPClient",
    "PageIndexHTTPError",
    "PageIndexManagementHTTPView",
    "PageIndexResearchHTTPView",
]

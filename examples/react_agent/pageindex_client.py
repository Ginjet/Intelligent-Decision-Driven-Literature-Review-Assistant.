"""Injectable standard-library client for the public PageIndex HTTP API."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlencode

from .trace import TraceRecorder


@dataclass(frozen=True, slots=True)
class TransportResponse:
    status: int
    payload: dict[str, object]


class JsonTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        payload: dict[str, object] | None,
        timeout: float,
    ) -> TransportResponse:
        raise RuntimeError("Protocol method")


class PageIndexTransportError(RuntimeError):
    """Raised when an HTTP response cannot be obtained or decoded."""


def _decode_object(raw: bytes) -> dict[str, object]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PageIndexTransportError("PageIndex returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise PageIndexTransportError("PageIndex response must be a JSON object")
    return payload


class UrllibJsonTransport:
    def request(
        self,
        method: str,
        url: str,
        payload: dict[str, object] | None,
        timeout: float,
    ) -> TransportResponse:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib_request.Request(
            url,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib_request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                status = response.getcode()
        except urllib_error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except (urllib_error.URLError, TimeoutError, OSError) as exc:
            raise PageIndexTransportError(
                f"Could not reach PageIndex at {url}: {exc}"
            ) from exc
        return TransportResponse(status=status, payload=_decode_object(raw))


class PageIndexHttpError(RuntimeError):
    """A top-level public error returned by PageIndex."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, object],
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        super().__init__(f"PageIndex returned HTTP {status} ({code}): {message}")


class PageIndexClient:
    def __init__(
        self,
        base_url: str,
        timeout: float,
        transport: JsonTransport,
        trace: TraceRecorder,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip().rstrip("/"):
            raise ValueError("base_url must be non-empty")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive number")
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = float(timeout)
        self.transport = transport
        self.trace = trace

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None,
        query: Mapping[str, object | None] | None,
        step: int,
    ) -> dict[str, object]:
        query_values = {
            key: value for key, value in (query or {}).items() if value is not None
        }
        suffix = f"?{urlencode(query_values)}" if query_values else ""
        request_path = f"{path}{suffix}"
        started = time.perf_counter()
        response = self.transport.request(
            method,
            f"{self.base_url}{request_path}",
            payload,
            self.timeout,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        if (
            isinstance(response.status, bool)
            or not isinstance(response.status, int)
            or not isinstance(response.payload, dict)
        ):
            raise PageIndexTransportError("Transport returned an invalid response")
        self.trace.http_completed(
            step,
            method,
            request_path,
            response.status,
            elapsed_ms,
        )
        payload_object = dict(response.payload)
        if 200 <= response.status < 300:
            return payload_object

        error = payload_object.get("error")
        error_body = error if isinstance(error, Mapping) else {}
        raw_code = error_body.get("code")
        raw_message = error_body.get("message")
        raw_details = error_body.get("details")
        code = (
            raw_code.strip()
            if isinstance(raw_code, str) and raw_code.strip()
            else "http_error"
        )
        message = (
            raw_message.strip()
            if isinstance(raw_message, str) and raw_message.strip()
            else f"PageIndex returned HTTP {response.status}."
        )
        details = dict(raw_details) if isinstance(raw_details, Mapping) else {}
        raise PageIndexHttpError(response.status, code, message, details)

    def list_documents(
        self,
        *,
        cursor: str | None = None,
        limit: int | None = None,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "GET",
            "/agent/documents",
            None,
            {"cursor": cursor, "limit": limit},
            step,
        )

    def document_descriptors(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/documents/descriptors",
            {"document_refs": refs},
            None,
            step,
        )

    def search(
        self,
        payload: dict[str, object],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request("POST", "/agent/search", payload, None, step)

    def node_descriptors(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/nodes/descriptors",
            {"node_refs": refs},
            None,
            step,
        )

    def document_tree(
        self,
        document_ref: dict[str, object],
        token_budget: int,
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/tree",
            {"document_ref": document_ref, "token_budget": token_budget},
            None,
            step,
        )

    def node_guide(
        self,
        payload: dict[str, object],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST", "/agent/tree/node-guide", payload, None, step
        )

    def evidence_refs(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/evidence/refs",
            {"node_refs": refs},
            None,
            step,
        )

    def line_ranges(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/evidence/lines",
            {"line_range_refs": refs},
            None,
            step,
        )

    def parsed_pages(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/evidence/pages",
            {"page_refs": refs, "include": ["text", "blocks", "assets"]},
            None,
            step,
        )

    def rendered_pages(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/evidence/rendered-pages",
            {"page_refs": refs},
            None,
            step,
        )

    def assets(
        self,
        refs: list[dict[str, object]],
        *,
        step: int,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            "/agent/evidence/assets",
            {"asset_refs": refs},
            None,
            step,
        )


__all__ = [
    "JsonTransport",
    "PageIndexClient",
    "PageIndexHttpError",
    "PageIndexTransportError",
    "TransportResponse",
    "UrllibJsonTransport",
]

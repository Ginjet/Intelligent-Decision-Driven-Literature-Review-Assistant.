"""Exercise the PageIndex backend through its public HTTP API only."""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


JsonObject = dict[str, Any]


class BackendHttpError(RuntimeError):
    """An HTTP error returned by the PageIndex backend."""

    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.payload = payload
        super().__init__(f"PageIndex backend returned HTTP {status}")


class BackendClient:
    """Small standard-library client for the documented backend workflow."""

    def __init__(self, base_url: str, *, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session_id = f"example_{uuid4().hex}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> JsonObject:
        headers = {"Accept": "application/json"}
        headers["X-PageIndex-Session-ID"] = self.session_id
        if content_type is not None:
            headers["Content-Type"] = content_type
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            raw = exc.read()
            try:
                payload: object = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {"error": {"code": "invalid_http_response"}}
            raise BackendHttpError(exc.code, payload) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"Could not reach PageIndex backend at {self.base_url}: {exc}"
            ) from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("PageIndex backend returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("PageIndex backend response must be a JSON object")
        return payload

    def get(self, path: str, **query: object) -> JsonObject:
        values = {key: value for key, value in query.items() if value is not None}
        suffix = f"?{urlencode(values)}" if values else ""
        return self._request("GET", f"{path}{suffix}")

    def post(self, path: str, payload: JsonObject) -> JsonObject:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return self._request(
            "POST",
            path,
            body=body,
            content_type="application/json",
        )

    def upload(self, path: Path, *, mode: str) -> JsonObject:
        boundary = f"PageIndexBoundary{uuid4().hex}"
        filename = path.name.replace('"', "%22").replace("\r", "").replace("\n", "")
        media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        parts = [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="mode"\r\n\r\n',
            mode.encode("utf-8"),
            b"\r\n",
            f"--{boundary}\r\n".encode(),
            (
                'Content-Disposition: form-data; name="file"; '
                f'filename="{filename}"\r\n'
            ).encode("utf-8"),
            f"Content-Type: {media_type}\r\n\r\n".encode(),
            path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        return self._request(
            "POST",
            "/documents",
            body=b"".join(parts),
            content_type=f"multipart/form-data; boundary={boundary}",
        )


def _display_value(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: (
                f"<{len(item)} base64 characters>"
                if key == "data_base64" and isinstance(item, str)
                else _display_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_display_value(item) for item in value]
    return value


def _print(label: str, payload: object) -> None:
    display = _display_value(payload)
    print(f"\n{label}\n{json.dumps(display, ensure_ascii=False, indent=2)}")


def _batch_value(payload: JsonObject, *, label: str) -> JsonObject | None:
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return None
    first = results[0]
    if not isinstance(first, dict):
        raise RuntimeError(f"{label} returned an invalid batch item")
    error = first.get("error")
    if error is not None:
        raise RuntimeError(f"{label} failed: {json.dumps(error, ensure_ascii=False)}")
    value = first.get("value")
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} returned an invalid value")
    return value


def _node_ref(doc_ref: JsonObject, node_id: str) -> JsonObject:
    return {
        "doc_id": doc_ref["doc_id"],
        "node_id": node_id,
        "document_revision": doc_ref["document_revision"],
    }


def _read_evidence(
    client: BackendClient,
    node_ref: JsonObject,
) -> None:
    resolved = client.post(
        "/agent/evidence/refs",
        {"node_refs": [node_ref]},
    )
    _print("node evidence refs", resolved)
    evidence = _batch_value(resolved, label="node evidence refs")
    if evidence is None:
        return

    line_range = evidence.get("line_range")
    if isinstance(line_range, dict):
        lines = client.post(
            "/agent/evidence/lines",
            {"line_range_refs": [line_range]},
        )
        _print("Markdown line evidence", lines)
        return

    page_refs = evidence.get("page_refs")
    if isinstance(page_refs, list) and page_refs:
        page_ref = page_refs[0]
        if not isinstance(page_ref, dict):
            raise RuntimeError("node evidence returned an invalid page ref")
        parsed = client.post(
            "/agent/evidence/pages",
            {
                "page_refs": [page_ref],
                "include": ["text", "blocks", "assets"],
            },
        )
        _print("parsed PDF page", parsed)
        rendered = client.post(
            "/agent/evidence/rendered-pages",
            {"page_refs": [page_ref]},
        )
        _print("rendered PDF page", rendered)

    asset_refs = evidence.get("extracted_asset_refs")
    if isinstance(asset_refs, list) and asset_refs:
        asset_ref = asset_refs[0]
        if not isinstance(asset_ref, dict):
            raise RuntimeError("node evidence returned an invalid asset ref")
        asset = client.post(
            "/agent/evidence/assets",
            {"asset_refs": [asset_ref]},
        )
        _print("extracted PDF asset", asset)


def run(args: argparse.Namespace) -> None:
    document = args.document.expanduser().resolve(strict=True)
    if not document.is_file():
        raise RuntimeError(f"document is not a file: {document}")

    client = BackendClient(args.base_url, timeout=args.timeout)
    added = client.upload(document, mode=args.document_mode)
    _print("uploaded document", added)
    doc_ref = {
        "doc_id": added["doc_id"],
        "document_revision": added["document_revision"],
    }

    current = client.get("/agent/documents", limit=50)
    _print("current document refs", current)
    descriptors = client.post(
        "/agent/documents/descriptors",
        {"document_refs": [doc_ref]},
    )
    _print("document descriptor", descriptors)

    search = client.post(
        "/agent/search",
        {
            "query": args.query,
            "levels": ["document", "section", "node"],
            "doc_ids": [doc_ref["doc_id"]],
            "mode": args.search_mode,
            "bm25_union_top_k": args.bm25_union_top_k,
            "allow_degraded": args.allow_degraded,
        },
    )
    _print("search candidates", search)

    roots = client.post(
        "/agent/tree/roots",
        {"document_ref": doc_ref, "limit": 50},
    )
    _print("root nodes", roots)
    bounded_tree = client.post(
        "/agent/tree",
        {
            "document_ref": doc_ref,
            "token_budget": args.tree_token_budget,
        },
    )
    _print("bounded document tree", bounded_tree)

    node_hits = search.get("node_hits")
    selected: JsonObject | None = None
    if isinstance(node_hits, list) and node_hits and isinstance(node_hits[0], dict):
        hit = node_hits[0]
        node_id = hit.get("node_id")
        if isinstance(node_id, str):
            selected = _node_ref(doc_ref, node_id)
    if selected is None:
        root_ids = roots.get("root_node_ids")
        if isinstance(root_ids, list) and root_ids and isinstance(root_ids[0], str):
            selected = _node_ref(doc_ref, root_ids[0])
    if selected is None:
        print("\nNo node was available for navigation or evidence reads.")
        return

    node = client.post(
        "/agent/nodes/descriptors",
        {"node_refs": [selected]},
    )
    _print("selected node descriptor", node)
    guide = client.post(
        "/agent/tree/node-guide",
        {"node_ref": selected, "limit": 50},
    )
    _print("selected node guide", guide)
    _read_evidence(client, selected)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Upload a document and exercise PageIndex search, navigation, and "
            "evidence endpoints over HTTP."
        )
    )
    parser.add_argument("document", type=Path, help="PDF, Markdown, or .markdown file")
    parser.add_argument("query", help="search query")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="backend base URL (default: %(default)s)",
    )
    parser.add_argument(
        "--document-mode",
        choices=("auto", "pdf", "md"),
        default="auto",
        help="upload parser mode (default: %(default)s)",
    )
    parser.add_argument(
        "--search-mode",
        choices=("auto", "semantic", "bm25", "fusion"),
        default="auto",
        help="candidate search mode (default: %(default)s)",
    )
    parser.add_argument(
        "--bm25-union-top-k",
        type=int,
        default=0,
        help="BM25-only candidates to union into Semantic search",
    )
    parser.add_argument(
        "--allow-degraded",
        action="store_true",
        help="allow raw candidates when the configured reranker is unavailable",
    )
    parser.add_argument(
        "--tree-token-budget",
        type=int,
        default=4000,
        help="maximum estimated tokens for the bounded tree read",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="per-request timeout in seconds (default: %(default)s)",
    )
    return parser


def main() -> None:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="backslashreplace")
    args = _parser().parse_args()
    if args.bm25_union_top_k < 0:
        raise SystemExit("--bm25-union-top-k must be non-negative")
    if args.bm25_union_top_k and args.search_mode not in {"auto", "semantic"}:
        raise SystemExit("--bm25-union-top-k requires --search-mode auto or semantic")
    if args.tree_token_budget < 1:
        raise SystemExit("--tree-token-budget must be positive")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive")
    try:
        run(args)
    except BackendHttpError as exc:
        _print(f"HTTP {exc.status} error", exc.payload)
        raise SystemExit(1) from exc
    except (KeyError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()

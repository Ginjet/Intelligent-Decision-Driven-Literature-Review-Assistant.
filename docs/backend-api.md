# PageIndex Backend HTTP API

This API exposes synchronous document management plus Agent-facing search,
navigation, and evidence reads. It is an identity and evidence service: the
calling Agent owns task state, decides whether evidence is sufficient, chooses
the tree-search strategy, and writes the final answer.

The backend does **not** provide an answer endpoint. Search mode `tree` is not
supported; valid search modes are `auto`, `semantic`, `bm25`, and `fusion`.

This document is the stable integration boundary for an Agent. A client only
needs the HTTP API, the JSON request and response shapes, revision-bound refs,
and the status/error semantics documented below. The repository's formal Agent
UI is implemented separately in `pageindex_agent`; it is not part of this
backend contract. Another Agent can use its own configuration, model protocol,
state representation, citation format, and transport client.

## Agent integration contract

The backend provides identity, candidate navigation, and evidence access. The
calling Agent retains responsibility for question state, search strategy,
evidence sufficiency, optional visual-model use, answer generation, and final
citation policy.

A minimal document-question workflow is:

1. Call `POST /agent/search` with the user's query. Treat returned document and
   node hits as navigation candidates only; they are not evidence text.
2. Optionally call the descriptor or tree endpoints to choose and refine
   revision-bound `NodeRef` values. These responses are also navigation data.
3. Call `POST /agent/evidence/refs` for selected nodes to obtain concrete line,
   page, or asset references.
4. Read the concrete evidence with `/agent/evidence/lines`,
   `/agent/evidence/pages`, `/agent/evidence/assets`, or
   `/agent/evidence/rendered-pages` as appropriate for the document and task.
5. Maintain Agent-owned state, decide whether the observations are sufficient,
   and generate an answer or continue navigation. Only the Agent can decide
   when a task is complete.
6. If a response reports `stale_revision`, discard the affected old refs,
   refresh the current DocumentRef or search results, and construct new refs.

`GET /agent/documents`, document descriptors, tree roots, node guides, full-tree
reads, rendered pages, and extracted assets are optional capabilities. A new
Agent can choose a smaller or different navigation policy while preserving the
same ref and evidence rules. Batch endpoints preserve input order and expose
per-item errors; a client may use those batches or issue separate requests.

The backend does not require a particular LLM, prompt format, tool registry,
conversation replay format, trace format, or Agent scheduler. It also does not
require the caller to execute requests serially or in parallel. Whether to batch,
parallelize, retry, or limit work is the caller's resource and consistency
policy; the backend contract is the behavior of each HTTP request and its
documented batch semantics.

## Start the local server

Install the locked environment, choose a persistent workspace, and start the
FastAPI factory:

```powershell
uv sync --frozen
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

`PAGEINDEX_WORKSPACE` defaults to `workspace` when it is unset or empty. The
backend reads its backend settings from `config/backend.toml` and the selected
`.env.local`; process environment variables override the dotenv file. The
server creates one shared runtime for that
workspace and closes it on shutdown.
Before accepting requests, the application preflights the configured reranker.
When `PAGEINDEX_RERANKER_REQUIRED=true`, a model or runtime initialization
failure aborts startup with the original failure recorded in the server log.
Keep the server bound to `127.0.0.1` unless an authentication and TLS layer is
placed in front of it; this local API does not implement authentication. See
the repository [security policy](../SECURITY.md) before exposing the service.

The base URL used below is `http://127.0.0.1:8000`. Interactive OpenAPI docs are
available at `/docs`, and the schema is available at `/openapi.json`.

## Identity and revision rules

Every read uses an immutable reference. The common reference shapes are:

```json
{
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

```json
{
  "doc_id": "doc_01",
  "node_id": "0001",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

A page ref adds `physical_page`; a Markdown line-range ref adds `start_line` and
`end_line`; an extracted-asset ref adds a stable `asset_id`.

Updating a document keeps its `doc_id` but may publish a new
`document_revision`. Every NodeRef, PageRef, LineRangeRef, and ExtractedAssetRef
from the previous revision is then stale. A stale top-level request returns HTTP
`409` with code `stale_revision`. Do not copy a new revision into an old ref:
list current DocumentRefs or search again, then derive fresh evidence refs.

Re-uploading byte-identical content returns `changed: false` and preserves the
active revision.

## Endpoint summary

### Management endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/documents` | Add a PDF or Markdown document |
| `PUT` | `/documents/{doc_id}` | Replace the active content for a stable document ID |
| `DELETE` | `/documents/{doc_id}` | Delete a document and its derived indexes |
| `GET` | `/documents` | List management descriptors |

### Agent endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/agent/search` | Retrieve ranked document and node identities |
| `GET` | `/agent/documents` | List current DocumentRefs |
| `POST` | `/agent/documents/descriptors` | Resolve DocumentRefs to descriptors |
| `POST` | `/agent/nodes/descriptors` | Resolve NodeRefs to safe summaries and direct visual locators |
| `POST` | `/agent/tree/roots` | List root node IDs for one document |
| `POST` | `/agent/tree/node-guide` | Read one-hop parent, node, and child summaries |
| `POST` | `/agent/tree` | Read a full tree only when it fits a token budget |
| `POST` | `/agent/evidence/refs` | Resolve NodeRefs to page, asset, or line refs |
| `POST` | `/agent/evidence/lines` | Read Markdown line ranges |
| `POST` | `/agent/evidence/pages` | Read parsed PDF page evidence |
| `POST` | `/agent/evidence/assets` | Read extracted PDF assets as base64 |
| `POST` | `/agent/evidence/rendered-pages` | Render PDF pages as PNG base64 |
| `GET` | `/agent/documents/{doc_id}/source` | Read the revision-bound original PDF bytes |

The two document-list endpoints intentionally differ: `/documents` returns
descriptors for operators, while `/agent/documents` returns only versioned
DocumentRefs for Agent workflows.

## Local session observability

The backend records a best-effort event timeline in
`.local/runtime/sessions.sqlite3` relative to the project directory used to
start the server. The database is local runtime state and is ignored by Git.
By default, each HTTP request gets a generated session ID. To join several
Agent requests into one conversation, send the same
`X-PageIndex-Session-ID` value on each request and optionally send
`X-PageIndex-Turn-ID` for each turn. The backend returns the generated or
accepted session and request IDs in response headers.

The timeline stores raw request bodies, response bodies, request paths, status
codes, durations, error details, and internal events. JSON and text bodies are
stored directly in the event JSON; binary bodies are stored as base64. Backend
parser LLM events store the full model input messages, prompt, retry
information, and response. This is intentionally unredacted for personal local debugging, so
the database may grow quickly and can contain credentials or private content.
This file is separate from the formal Agent conversation database at
`.local/runtime/agent/agent.db`, which stores conversations, turns, messages,
progress, outcomes, and citations. The Agent database path is configured by
`[storage].sqlite_path` in `config/agent.toml`.

For local debugging only, set `PAGEINDEX_DEBUG_SESSIONS=true` before starting
the server. This enables read-only endpoints:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/debug/sessions` | List recent sessions |
| `GET` | `/debug/sessions/{session_id}` | Read one session timeline |

Keep the server bound to localhost when enabling these endpoints. A custom
database path can be supplied with `PAGEINDEX_SESSION_DB`. Delete the database
manually when its captured content is no longer needed.

## Document management

Uploads use `multipart/form-data` with a required `file` field and optional
`mode` field. `mode` is `auto` by default and also accepts `pdf` or `md`. The
filename must end in `.pdf`, `.md`, or `.markdown`, and an explicit mode must
match the filename.

Add a document:

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/documents `
  -F "file=@/path/to/example.md" `
  -F "mode=auto"
```

Successful adds return HTTP `201`:

```json
{
  "action": "add",
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "document_type": "md",
  "doc_name": "example.md",
  "changed": true,
  "previous_revision": null
}
```

Replace the current content without changing `doc_id`:

```powershell
curl.exe -sS -X PUT http://127.0.0.1:8000/documents/doc_01 `
  -F "file=@/path/to/replacement.md" `
  -F "mode=md"
```

List descriptors with optional decimal cursor and positive limit:

```powershell
curl.exe -sS "http://127.0.0.1:8000/documents?limit=50"
```

```json
{
  "documents": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "document_type": "md",
      "doc_name": "example.md",
      "doc_description": "Example document",
      "line_count": 120
    }
  ],
  "next_cursor": null
}
```

Delete the active document:

```powershell
curl.exe -sS -X DELETE http://127.0.0.1:8000/documents/doc_01
```

Document mutations are synchronous. A success response means the document,
catalog, and derived indexes were published together; failed preparation does
not expose a partially updated document.

## Search

`POST /agent/search` accepts this request:

```json
{
  "query": "What controls the reporting deadline?",
  "levels": ["document", "section", "node"],
  "doc_ids": ["doc_01"],
  "mode": "auto",
  "bm25_union_top_k": 0,
  "allow_degraded": false
}
```

`query` is required. The other fields default to the values shown, except
`doc_ids`, which defaults to all active documents. `levels` and `doc_ids` must
not contain duplicates.

The response contains ranked identities, not evidence text or an answer:

```json
{
  "mode_used": "semantic_rerank",
  "visible_top_k": 10,
  "candidate_pool_size": 1,
  "document_hits": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "match_level": "document",
      "rank": 1
    }
  ],
  "node_hits": [
    {
      "doc_id": "doc_01",
      "node_id": "0001",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "match_level": "section",
      "rank": 1,
      "retrieval_rank": 3,
      "reranker_score": 0.91
    }
  ],
  "warnings": [],
  "diagnostics": {
    "requested_levels": ["document", "section", "node"],
    "channels": ["semantic"],
    "bm25_union": {
      "requested_top_k": 0,
      "used": false,
      "semantic_pool_preserved": true
    },
    "reranker": {
      "requested": true,
      "used": true
    }
  }
}
```

`visible_top_k` is the recommended first evidence-reading prefix. `node_hits`
contains the complete safe candidate pool, so an Agent can expand from the
first 10 to 15, 30, or the full pool without running search again. Always read
the returned `mode_used`, `warnings`, and diagnostics; do not infer the actual
execution path from the requested mode.

### BM25 union

`bm25_union_top_k` controls candidate expansion on normal `auto` or `semantic`
searches:

- `0` keeps the healthy Semantic K40 pool without a BM25 union.
- `N > 0` appends BM25 Top-N nodes not already in Semantic K40, deduplicates by
  NodeRef, preserves all Semantic candidates, and reranks the complete union.
- A positive value requires `section` or `node` in `levels` and is invalid with
  `bm25` or `fusion` mode.
- It does not disable the configured BM25 fallback when Semantic is unavailable
  in `auto` mode.

Example union request:

```json
{
  "query": "termination notice period",
  "levels": ["section", "node"],
  "mode": "auto",
  "bm25_union_top_k": 15,
  "allow_degraded": false
}
```

### Explicit degradation

The reranker is part of the normal quality path. If it is unavailable,
`allow_degraded: false` returns a service error instead of silently returning a
lower-quality ranking. Set `allow_degraded: true` only when the caller accepts
raw candidate ordering:

```json
{
  "query": "termination notice period",
  "levels": ["section", "node"],
  "mode": "auto",
  "bm25_union_top_k": 0,
  "allow_degraded": true
}
```

A degraded success uses a `mode_used` such as `semantic_degraded` or
`bm25_fallback_degraded` and includes a reranker warning. Degradation permission
does not convert arbitrary search failures into successes.

## Discovery and navigation

List current refs:

```http
GET /agent/documents?limit=50
```

```json
{
  "documents": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ],
  "next_cursor": null
}
```

Resolve document descriptors in request order:

```http
POST /agent/documents/descriptors
Content-Type: application/json
```

```json
{
  "document_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

Resolve node descriptors by sending the same shape to
`POST /agent/nodes/descriptors` under the `node_refs` key, with `node_id` added
to each ref. When a node directly owns parser-extracted visuals, its descriptor
also includes compact `visual_items`: each item has a stable visual ID, type,
physical page, caption or table title, and an optional extracted asset ID. These
are candidate locators for an Agent to inspect, not evidence or citations.

List roots:

```json
{
  "document_ref": {
    "doc_id": "doc_01",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "cursor": null,
  "limit": 50
}
```

Send that body to `POST /agent/tree/roots`. It returns `root_node_ids`. For any
interesting node, send a NodeRef plus optional child cursor and limit to
`POST /agent/tree/node-guide`:

```json
{
  "node_ref": {
    "doc_id": "doc_01",
    "node_id": "0004",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "cursor": null,
  "limit": 50
}
```

The response is one atomic read of the direct parent, current node, and current
page of direct children:

```json
{
  "doc_id": "doc_01",
  "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "parent": {
    "node_id": "0001",
    "summary": "Parent text summary",
    "visual_summary": "Parent visual summary"
  },
  "node": {
    "node_id": "0004",
    "summary": "Current node text summary"
  },
  "children": [
    {
      "node_id": "0005",
      "summary": "Child text summary"
    }
  ],
  "next_cursor": null
}
```

Every guide item contains exactly `node_id`, `summary`, and, when available,
`visual_summary`. A missing text summary is returned as `""`; a missing visual
summary is omitted. Document identity appears only at the top level. A root has
`parent: null`, and a leaf has `children: []`.

Pagination applies only to `children`; `parent` and `node` are returned on every
page. A cursor beyond the child list succeeds with an empty list and
`next_cursor: null`. A non-decimal string cursor uses `invalid_cursor`, and a
non-positive integer limit uses `invalid_limit`; malformed input types use
`invalid_request`. To move upward, construct a new revision-bound NodeRef from
the top-level identity and `parent.node_id`. Guiding that parent reveals its
direct children, including siblings; choosing which relationship to follow
remains the calling Agent's responsibility.

`POST /agent/tree` is a bounded convenience read:

```json
{
  "document_ref": {
    "doc_id": "doc_01",
    "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "token_budget": 4000
}
```

When the tree fits, the response has `requires_navigation: false` and includes
`tree`. When it does not fit, it has `requires_navigation: true`, reports
`estimated_tokens`, omits `tree`, and includes `root_nodes`. Each root item has
the `node_id`, title, summary, and `has_children` needed to choose a navigation
path; document identity remains at the response top level. Construct a NodeRef
from that identity and a selected root `node_id`, then continue with Node Guide.
The backend never performs the Agent's tree-search strategy.

## Evidence reads

First resolve selected NodeRefs with `POST /agent/evidence/refs`:

```json
{
  "node_refs": [
    {
      "doc_id": "doc_01",
      "node_id": "0001",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

Markdown nodes return a `line_range`. Read one or more ranges with
`POST /agent/evidence/lines`:

```json
{
  "line_range_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "start_line": 20,
      "end_line": 45
    }
  ]
}
```

PDF nodes return `page_refs` and `extracted_asset_refs`. Read parsed pages with
`POST /agent/evidence/pages`; `include` accepts a unique subset of `text`,
`blocks`, and `assets`:

```json
{
  "page_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "physical_page": 3
    }
  ],
  "include": ["text", "blocks", "assets"]
}
```

Read extracted asset bytes with `POST /agent/evidence/assets`:

```json
{
  "asset_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "asset_id": "asset-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

The success value contains `media_type`, safe metadata, and `data_base64`; it
never exposes a source path. To obtain a visual page for an Agent-controlled VLM
workflow, send PageRefs to `POST /agent/evidence/rendered-pages`:

```json
{
  "page_refs": [
    {
      "doc_id": "doc_01",
      "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "physical_page": 3
    }
  ]
}
```

Rendered pages are PNG at the fixed `png@200dpi` profile and return image bytes
in `data_base64`. Deciding whether to invoke a VLM, inspect adjacent pages, or
accept an observation as final evidence remains the Agent's job.

For browser or document-viewer integrations, the original PDF can be read with
the active document revision in the query string:

```http
GET /agent/documents/doc_01/source?document_revision=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

The response is `application/pdf` with an inline disposition. The document ID
and revision are checked against the active workspace before any bytes are
returned; stale or non-PDF references are rejected.

## Batch partial success

Descriptor and evidence endpoints are ordered batch APIs. Their top-level HTTP
status is `200` when the batch itself is valid, even if individual refs fail.
Each result carries its original zero-based `input_index` and exactly one of
`value` or `error`:

```json
{
  "results": [
    {
      "input_index": 0,
      "value": {
        "doc_id": "doc_01",
        "document_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "document_type": "md",
        "doc_name": "example.md",
        "doc_description": "Example document",
        "line_count": 120
      }
    },
    {
      "input_index": 1,
      "error": {
        "code": "stale_revision",
        "message": "The reference does not match the active document revision.",
        "details": {
          "doc_id": "doc_02",
          "input_index": 1
        }
      }
    }
  ]
}
```

Handle each item independently. A malformed request or a backend contract
failure still produces a top-level non-`200` error.

## Status codes and errors

| Status | Meaning |
| --- | --- |
| `200` | Successful read, update, delete, search, or valid batch |
| `201` | Document added and published |
| `404` | Requested document, node, line, page, asset, or render is unavailable |
| `409` | The supplied identity conflicts with active state, commonly `stale_revision` |
| `422` | JSON, multipart input, refs, pagination, token budget, or search options are invalid |
| `500` | Internal failure or a backend service violated its response contract |
| `503` | A required parser, index, retrieval channel, reranker, or service is unavailable |

Top-level errors always use this safe envelope:

```json
{
  "error": {
    "code": "stale_revision",
    "message": "The reference does not match the active document revision.",
    "details": {
      "doc_id": "doc_01",
      "requested_revision": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "current_revision": "sha256:abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
    }
  }
}
```

Messages and details are projected through a public allowlist and do not expose
workspace paths, source text, credentials, or arbitrary service diagnostics.
Search `warnings` and per-item batch `error` values use the same error body
shape without changing an otherwise successful top-level status.

## Standard-library client example

[`examples/backend_agent_client.py`](../examples/backend_agent_client.py) uses
only Python's standard library and communicates exclusively through HTTP. With
the server running:

```powershell
uv run python examples/backend_agent_client.py `
  /path/to/document.pdf `
  "What were the reported annual results?" `
  --allow-degraded
```

Use `--bm25-union-top-k 15` to exercise union retrieval, or omit
`--allow-degraded` when a reranker is configured and required.

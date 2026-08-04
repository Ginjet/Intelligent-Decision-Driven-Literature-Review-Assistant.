# PageIndex Backend Environment

## Base environment

PageIndex supports Python 3.12. [uv](https://docs.astral.sh/uv/) is the
recommended package and environment manager. Install the locked runtime from
the repository root:

```powershell
uv sync --frozen
```

`pyproject.toml` and `uv.lock` are the dependency sources of truth. The lock
includes MinerU, PyTorch, Transformers, FAISS, and the HTTP runtime. See
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) for licensing information
that applies independently to third-party packages.

Set a persistent workspace when starting the server:

```powershell
$env:PAGEINDEX_WORKSPACE = "workspace"
uv run uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

`PAGEINDEX_WORKSPACE` defaults to `workspace`. The API has no built-in
authentication or TLS and should remain bound to loopback unless a suitable
security layer is placed in front of it. See [`SECURITY.md`](../SECURITY.md).

Backend request timelines, including raw request/response and backend parser
LLM content, are stored locally at `.local/runtime/sessions.sqlite3` relative to
the project directory used to start the server. Set `PAGEINDEX_SESSION_DB` to
override the path. Set `PAGEINDEX_DEBUG_SESSIONS=true` to enable the read-only
local session inspection endpoints; keep the server bound to loopback when they
are enabled. The database is intentionally unredacted and should be deleted
when it is no longer needed.

The formal Local Research Agent stores its own conversation and research state
separately in `.local/runtime/agent/agent.db`, configured by
`[storage].sqlite_path` in [`config/agent.toml`](../config/agent.toml). The
Backend database is an HTTP and internal-event trace; it is not the Agent's
conversation database, and the Backend does not own the Agent's final answers.

[`config/backend.toml`](../config/backend.toml) is the versioned backend/RAG
configuration. The formal Agent uses [`config/agent.toml`](../config/agent.toml).
`.env.local` is the local environment for the backend and formal Agent. Every
assignment in the versioned templates has a Chinese comment. Precedence is
code defaults, the selected TOML, the selected dotenv file, process environment,
then explicit Python or CLI arguments.

## Environment Selection

`PAGEINDEX_ENV_FILE` is a bootstrap variable supplied by a launcher or the
process environment. It must not be written into either dotenv file. When it is
unset, the loader reads the optional `.env.local` from the repository root. When
it is set, the path is resolved from the process working directory unless
absolute, and the selected file is required. A missing, unreadable, or malformed
selected file fails startup and never falls back to another environment file.

The selected dotenv values are loaded once and then overlaid by process
variables. An explicit Python environment mapping is already a complete
snapshot and does not read any file. The backend carries that snapshot through
Runtime, parser operations, LLM lookup, and MinerU subprocess creation. The
formal Agent captures the same snapshot when resolving its profile credential
and PageIndex endpoint.

Prepare and start the new backend locally with:

```powershell
Copy-Item .env.local.example .env.local
pwsh -File scripts/start_pageindex_backend.ps1
```

Start the formal Agent in a second terminal with the same selected file:

```powershell
pwsh -File scripts/start_pageindex_agent.ps1
```

The launcher preserves system variables such as `PATH` and removes inherited
project conflicts (`PAGEINDEX_*`, provider credentials, `MINERU_*`, and legacy
OpenAI base URL variables) before overlaying `.env.local`.

When the `backend` target starts, it checks the configured local Ollama endpoint
before launching Uvicorn. If the endpoint is unavailable and the target is a
local HTTP address, the launcher starts `ollama serve` as a hidden child process
and waits for `/api/tags` to become healthy. An already-running Ollama instance
is reused, remote endpoints are never started locally, and the Ollama process is
left running when Backend exits. Startup logs are written to
`.local/runtime/ollama/serve.log`.

To disable this behavior for one launch:

```powershell
pwsh -File scripts/start_pageindex_backend.ps1 -NoAutoStartOllama
```

## Runtime capabilities

The required runtime depends on the capabilities enabled for a deployment.
PageIndex does not require a particular GPU model or fixed amount of VRAM.

| Capability | Runtime requirement |
| --- | --- |
| HTTP API, workspace, Markdown, BM25, native PDF parsing | Python environment installed from the lock; the native PDF parser is the default and does not require MinerU models |
| Semantic retrieval | An embedding provider; the default is Ollama at `http://127.0.0.1:11434` with `qwen3-embedding:0.6b` |
| Local reranking | PyTorch/Transformers and the configured Hugging Face model; device `auto` uses CUDA when available and otherwise CPU |
| MinerU PDF parsing | The installed MinerU CLI plus its model assets and the compute supported by the selected MinerU backend |
| LLM-assisted tree metadata | A configured model and its provider credentials or endpoint |

CPU execution is supported for the native parser and local reranker, although
model inference can be substantially slower than on an appropriate accelerator.
Model memory requirements depend on the selected model, batch size, document
size, and parser backend; size deployment resources for the actual workload.

## PDF parser selection

MinerU is an installed dependency, not an optional extra. Installation alone
does not activate it:

- `pdf_parser="native"` is the default and uses native extraction.
- `pdf_parser="mineru"` requires MinerU to succeed; an unavailable CLI or
  parser failure is reported as an error.
- `pdf_parser="auto"` tries MinerU and records the fallback chain when it must
  use the configured native fallback.

Start the backend with `uv run` or from an activated virtual environment so the
installed `mineru` executable is on `PATH`. Calling `.venv\Scripts\python.exe`
by absolute path does not itself update `PATH`; a custom launcher must prepend
`.venv\Scripts` and should verify `Get-Command mineru` before starting Uvicorn.

Parser selection and MinerU backend options are `BackendSettings` values. They
can be supplied through a settings mapping when constructing `Runtime`, or
through `[pageindex.parser]` in `config/backend.toml`. MinerU's own runtime
variables, such as `MINERU_DEVICE_MODE` and `MINERU_MODEL_SOURCE`, are interpreted
by MinerU. Do not hard-code machine-specific cache paths in PageIndex settings or
public documentation.

## Search configuration

The default quality path uses Ollama embeddings, FAISS on CPU, and a local
Hugging Face reranker. Start Ollama and make the configured embedding model
available before relying on semantic search:

```powershell
ollama pull qwen3-embedding:0.6b
```

The Ollama endpoint defaults to `http://127.0.0.1:11434` and can be overridden:

```powershell
$env:PAGEINDEX_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
```

Supported search-related environment variables are:

```text
PAGEINDEX_PDF_PARSER
PAGEINDEX_MINERU_BACKEND
PAGEINDEX_MINERU_FALLBACK_BACKEND
PAGEINDEX_FALLBACK_PARSER
PAGEINDEX_MINERU_HYBRID_BATCH_RATIO
PAGEINDEX_MINERU_TREE_BUILDER
PAGEINDEX_EMBEDDING_PROVIDER
PAGEINDEX_EMBEDDING_MODEL
PAGEINDEX_EMBEDDING_ENDPOINT
PAGEINDEX_EMBEDDING_CREDENTIAL_ENV
PAGEINDEX_EMBEDDING_DIMENSIONS
PAGEINDEX_EMBEDDING_TIMEOUT
PAGEINDEX_EMBEDDING_BATCH_SIZE
PAGEINDEX_EMBEDDING_QUERY_INSTRUCTION
PAGEINDEX_FAISS_DEVICE
PAGEINDEX_BM25_UNION_TOP_K
PAGEINDEX_BM25_FALLBACK_ENABLED
PAGEINDEX_RERANKER_PROVIDER
PAGEINDEX_RERANKER_MODEL
PAGEINDEX_RERANKER_REVISION
PAGEINDEX_RERANKER_INSTRUCTION
PAGEINDEX_RERANKER_MAX_LENGTH
PAGEINDEX_RERANKER_BATCH_SIZE
PAGEINDEX_RERANKER_DTYPE
PAGEINDEX_RERANKER_CANDIDATES
PAGEINDEX_RERANKER_REQUIRED
PAGEINDEX_ALLOW_DEGRADED
PAGEINDEX_OLLAMA_BASE_URL
```

The backend treats reranking as required by default. A caller that explicitly
accepts lower-quality raw ordering can set `allow_degraded` on a search request;
see the [HTTP API guide](backend-api.md) for the precise behavior.

The API lifespan preflights the configured reranker before accepting requests.
When reranking is required, a registry, model factory, or model readiness failure
aborts startup and logs the failing component, exception type, and message. This
keeps model loading and download latency out of the first Agent search. Optional
rerankers report unavailable preflight diagnostics and may use explicit degraded
search instead.

For a pinned Hugging Face revision, the reranker first resolves an exact local
snapshot and loads from that path without contacting Hub metadata services. If
the snapshot is not cached, normal `from_pretrained` download behavior remains
available and any network or model error is surfaced by startup preflight.

## LLM and secrets

Document tree generation uses `[pageindex.enrichment]` in
[`config/backend.toml`](../config/backend.toml). The corresponding
`PAGEINDEX_LLM_*` variables remain supported as explicit backend/process
overrides; they are intentionally absent from `.env.local.example`. Provider
credentials belong in the selected local
environment or process environment. Never commit a populated dotenv file, API
keys, access tokens, private model URLs containing credentials, or local cache
paths.

The legacy/process enrichment overrides are `PAGEINDEX_LLM_MODEL`,
`PAGEINDEX_LLM_BASE_URL`, `PAGEINDEX_LLM_WIRE_API`,
`PAGEINDEX_LLM_REASONING_EFFORT`, `PAGEINDEX_LLM_THINKING`,
`PAGEINDEX_LLM_STORE`, `PAGEINDEX_LLM_TIMEOUT`, and
`PAGEINDEX_LLM_API_KEY_ENV`. The formal Agent model selection and transport use
the profiles in `config/agent.toml`.

Explicit `BackendSettings` mapping values take precedence over supported
environment overrides. Environment values take precedence over
`config/backend.toml`, which in turn takes precedence over dataclass defaults.
Unknown mapping keys are rejected by `load_settings()`.

## Installation verification

Verify the lock file, package build, and application import from the repository
root:

```powershell
uv lock --check
uv build --out-dir .local/artifacts/backend
uv run --frozen python -c "from index_tree import create_app; app = create_app(); print(app.title)"
```

Environment-specific model and accelerator checks should be maintained by the
deployment that owns those resources.

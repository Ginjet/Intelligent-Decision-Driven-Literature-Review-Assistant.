# Repository Guidelines
## 和用户的交互
- 用户一旦发出疑问，要回答清楚用户的问题，如果自己有疑虑，要追问，直到问题被彻底剖析清楚。在回答完用户的问题后，不直接进行下一步工作，而是向用户确认自己下一步要做什么，得到用户肯定后再继续工作。
## Project Structure & Module Organization

Three runnable Python packages plus a React frontend:

- `index_tree/` — the PageIndex RAG backend (FastAPI). `api/` is the HTTP boundary, `services/` holds the four application services, `domain/` has transport-independent refs/results, `infrastructure/` owns workspace, parsing, search, assets, and page rendering, and `observability/` records request/session debug traces. `flash/` is the native pdfium char-level PDF parser. `runtime.py` owns one workspace and shared service resources; `config.py` is the typed configuration entry point; `infrastructure/llm.py` exposes `llm_completion`/`llm_acompletion`.
- `pageindex_agent/` — the local research Agent. `gateway/` is the FastAPI workspace gateway (React UI + SSE + HTTP), `research/` is the LangGraph research loop, `infrastructure/` has the SQLite repository, OpenAI transport, model adapter, and PageIndex HTTP client, `ui/` has the React frontend source, and `bootstrap.py` is the composition root. `streamlit_app.py` is the Streamlit workbench entry.
- `pageindex_environment/` — shared env selection and process isolation; `python -m pageindex_environment.launcher backend|agent|workspace` starts each component with an isolated env file.

Config lives in `config/backend.toml` (reproducible RAG behavior) and `config/agent.toml` (model profiles, runtime limits, storage); secrets/machine differences go in `.env.local` (template: `.env.local.example`). Tests live under `tests/` (split `tests/backend/`, `tests/pageindex_agent/` and `tests/evaluation/`); HTTP-only clients under `examples/`; PowerShell launchers under `scripts/`. Feature work is typically preceded by a Chinese spec/plan under `docs/spec/` and `docs/plan/` (archived when done under `archive/`); the stable HTTP contract lives in `docs/backend-api.md`.

## Build, Test, and Development Commands

Python is pinned to 3.12 (`requires-python = ">=3.12,<3.13"`, `.python-version`). On Windows, `torch`/`torchvision` resolve from a dedicated `pytorch-cu128` index, so `uv sync` pulls large CUDA wheels.

Install runtime dependencies:

```bash
uv sync --frozen --dev
```

Run the test suite (`tests/backend/`, `tests/pageindex_agent/` and `tests/evaluation/`):

```bash
uv run --frozen pytest tests/
```

Run the full workspace verification (ruff + pytest + frontend typecheck/build, optional browser):

```powershell
pwsh -File .\scripts\verify_agent_workspace.ps1 -Reset -SkipBrowser
```

Start the whole stack (builds the React frontend, then starts backend on :8000 and gateway on :8501):

```powershell
pwsh -File .\scripts\start_agent_workspace.ps1    # -SkipBuild to reuse the last build
```

Start backend only (auto-starts local Ollama unless `-NoAutoStartOllama`):

```powershell
pwsh -File .\scripts\start_pageindex_backend.ps1
```

Backend without scripts (legacy compatible):

```bash
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

Exercise it through HTTP:

```bash
uv run python examples/backend_agent_client.py /path/to/document.pdf "bm25 query" "semantic question"
```

Playwright browser checks need Chromium installed first:

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = ".local/runtime/playwright-browsers"
uv run --frozen --no-sync playwright install chromium
```

## Coding Style & Naming Conventions

Use standard Python style with 4-space indentation. Prefer descriptive `snake_case` for functions, variables, and module-level helpers, and `PascalCase` for classes. Preserve typed Ref identities, HTTP DTO shapes, workspace schema, and stable public error codes. Do not add a replacement facade that mixes Agent state or answer generation into the backend.

## Testing Guidelines

Tests use `pytest` plus `unittest.mock` for LLM-facing behavior, split into `tests/backend/`, `tests/pageindex_agent/` and `tests/evaluation/`. Add tests under `tests/` with filenames like `test_<area>.py`, test classes named `Test...`, and methods named `test_...`. Mock `llm_completion`/`llm_acompletion` (from `index_tree/infrastructure/llm.py`) or use the deterministic fakes in `tests/pageindex_agent/conftest.py` (`FakeManagement`, `FakeResearch`, `ScriptedSession`) so tests are deterministic and do not require network or API keys. Default tests never call real model providers; live GPT/DeepSeek validation runs separately via `scripts/agentic_rag_smoke.py`.

## Commit & Pull Request Guidelines

Match the existing history: concise, imperative commit subjects, often prefixed `feat`/`fix`, mixing English and Chinese (e.g. `feat 现在进入会话时会自动滚到底部`, `Bound model argument correction retries`, `Fix TOC retry handling`). Pull requests should describe the behavior change, list test commands run, mention affected modules, and include sample output or screenshots when changing examples, notebooks, or generated result formats.

## Security & Configuration Tips

Keep secrets out of git. Store API keys in a local `.env.local` file (copy from `.env.local.example`), e.g. `OPENAI_API_KEY=...` or `DEEPSEEK_API_KEY=...`; `CHATGPT_API_KEY` is accepted as a fallback alias. Stable behavior config lives in `config/backend.toml` (backend/RAG) and `config/agent.toml` (model profiles, runtime limits, SQLite path); `.env.local` only holds credentials, local workspace paths, and service addresses. Env precedence: code defaults < TOML < selected dotenv file < process env < explicit params. Config and env overrides are validated by `index_tree.config.load_settings()` (and `pageindex_agent.config.load_agent_config`), and unknown config keys are rejected.

`config/agent.toml` selects the default model via `active_profile`; the frontend model picker only takes effect on the next turn and never rewrites `agent.toml`. `deepseek-v4-pro` is a reserved Responses profile and must not be used for real research turns until DeepSeek's endpoint supports it. Model credentials come from the profile's `credential_env` variable. Backend debug store (`.local/runtime/sessions.sqlite3`) saves raw, unredacted content (questions, prompts, tokens) — never commit or expose it publicly.

## Agent-Specific Instructions

### Workspace hygiene skill

Use the `organize-student-project-workspace` skill whenever a task creates,
moves, audits, or cleans generated files; changes which examples, tests, docs,
or configuration belong in Git; introduces worktrees or scratch space; or may
leave Agent-generated intermediates behind.

Before changing workspace layout or deleting files:

1. Inspect repository instructions, `git status`, ignored files, worktrees, and
   top-level entries.
2. Classify questionable paths as durable and tracked, local but necessary,
   generated and reproducible, temporary and disposable, or unknown and
   potentially valuable.
3. Present explicit keep, move, and delete lists, including recreation cost and
   data-loss risk, and obtain confirmation before destructive cleanup.

Keep durable source, examples, deterministic tests, formal docs, reusable
scripts, dependency declarations, and lockfiles in their established tracked
locations. Preserve `.env`, `.venv/`, datasets, and unknown user
material unless the user explicitly authorizes changing them.

Use `/.local/` as the single home for task-generated local output:

- `/.local/scratch/` for disposable probes and smoke-test workspaces;
- `/.local/runtime/` for tool caches, pytest state, logs, and service state;
- `/.local/artifacts/` for reproducible build output;
- `/.local/agent-runs/` for Agent traces and run records.

Route controllable output there before running tools. In particular, set uv,
pytest, and Ruff cache/output paths under `/.local/runtime/`, place build output
under `/.local/artifacts/`, and place temporary server workspaces and logs under
`/.local/scratch/` or `/.local/runtime/`. Set `PYTHONDONTWRITEBYTECODE=1` for
verification commands when bytecode caches are unnecessary. Do not create new
ad hoc root-level cache, result, or temporary directories.

An ignored path is not automatically an acceptable final state. Remove
disposable task output when work finishes, review every untracked path, verify
the final root layout and Git status, and report any permission-protected
leftovers separately. Do not use `.gitignore` as permanent storage for clutter.


When changing Agent RAG behavior or APIs, first read
`docs/backend-api.md`. Keep PageIndex as an identity, navigation, and evidence service; task state,
sufficiency decisions, tree-search strategy, VLM use, and final answers belong to the calling Agent
unless an approved design explicitly changes that boundary.

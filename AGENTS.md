# Repository Guidelines
## 和用户的交互
- 用户一旦发出疑问，要回答清楚用户的问题，如果自己有疑虑，要追问，直到问题被彻底剖析清楚。在回答完用户的问题后，不直接进行下一步工作，而是向用户确认自己下一步要做什么，得到用户肯定后再继续工作。
## Project Structure & Module Organization

`index_tree/api/` is the FastAPI boundary, `index_tree/services/` contains the four application services, `index_tree/domain/` contains transport-independent refs/results, and `index_tree/infrastructure/` owns workspace, parsing, search, assets, and page rendering. `index_tree/runtime.py` owns one workspace and shared service resources; `index_tree/config.py` is the typed configuration entry point. Tests live under `tests/`; HTTP-only clients live under `examples/`.

## Build, Test, and Development Commands

Install runtime dependencies:

```bash
uv sync --frozen --dev
```

Run the test suite:

```bash
uv run --frozen pytest tests/
```

Run the local backend:

```bash
uv run --frozen uvicorn index_tree.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

Exercise it through HTTP:

```bash
uv run python examples/backend_agent_client.py /path/to/document.pdf "question"
```

## Coding Style & Naming Conventions

Use standard Python style with 4-space indentation. Prefer descriptive `snake_case` for functions, variables, and module-level helpers, and `PascalCase` for classes. Preserve typed Ref identities, HTTP DTO shapes, workspace schema, and stable public error codes. Do not add a replacement facade that mixes Agent state or answer generation into the backend.

## Testing Guidelines

Tests use `pytest` plus `unittest.mock` for LLM-facing behavior. Add tests under `tests/` with filenames like `test_<area>.py`, test classes named `Test...`, and methods named `test_...`. Mock `llm_completion` or async LLM helpers when possible so tests are deterministic and do not require network or API keys.

## Commit & Pull Request Guidelines

This checkout has no existing commit history to mirror. Use concise, imperative commit subjects such as `Fix TOC retry handling` or `Add markdown workspace test`. Pull requests should describe the behavior change, list test commands run, mention affected modules, and include sample output or screenshots when changing examples, notebooks, or generated result formats.

## Security & Configuration Tips

Keep secrets out of git. Store API keys in a local `.env` file, for example `OPENAI_API_KEY=...`; `CHATGPT_API_KEY` is accepted as a fallback alias. Environment and explicit mapping overrides are validated by `index_tree.config.load_settings()`, and unknown config keys are rejected.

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
locations. Preserve `.env`, `.venv/`, `.codegraph/`, datasets, and unknown user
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

This repository should use CodeGraph for code exploration. Before exploring code, check whether `.codegraph/` exists at the repo root. If it is missing, manually run `codegraph init` to create the index, then use `codegraph_explore` or `codegraph explore "<query>"` before falling back to text search or direct file reads. Fall back only if CodeGraph indexing fails or the tool is unavailable.

When changing Agent RAG behavior or APIs, first read
`docs/superpowers/specs/2026-07-17-pageindex-agent-rag-backend-refactor-design.md` and
`docs/backend-api.md`. Keep PageIndex as an identity, navigation, and evidence service; task state,
sufficiency decisions, tree-search strategy, VLM use, and final answers belong to the calling Agent
unless an approved design explicitly changes that boundary.

param(
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = ".local/runtime/uv-cache"
$env:RUFF_CACHE_DIR = ".local/runtime/ruff-cache"

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    Write-Host "> $Command $($Arguments -join ' ')"
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Command"
    }
}

Invoke-Checked "uv" @("sync", "--frozen", "--dev")
Invoke-Checked "uv" @("run", "--frozen", "ruff", "check", "pageindex_environment", "pageindex_agent", "index_tree/config.py", "index_tree/runtime.py", "index_tree/api/app.py", "index_tree/infrastructure/document_parser.py", "index_tree/infrastructure/parsing/pdf_backend.py", "index_tree/infrastructure/search/semantic.py", "tests/backend/test_config.py", "tests/backend/test_environment_isolation.py", "tests/backend/test_mineru_subprocess.py", "tests/pageindex_agent", "tests/test_project_config_comments.py", "scripts")
Invoke-Checked "uv" @("run", "--frozen", "pytest", "-o", "cache_dir=.local/runtime/pytest-env", "tests/backend/test_config.py", "tests/backend/test_document_parser.py", "tests/backend/test_environment_isolation.py", "tests/backend/test_mineru_subprocess.py", "tests/pageindex_agent", "tests/test_project_config_comments.py", "-q")
Invoke-Checked "uv" @("run", "--frozen", "pytest", "-o", "cache_dir=.local/runtime/pytest-reference", "tests/agent_mvp")

if ($Full) {
    Invoke-Checked "uv" @("run", "--frozen", "pytest", "-o", "cache_dir=.local/runtime/pytest-full", "tests")
}

Write-Host "Agent demo verification passed. Live provider smoke tests remain explicit and are not run by this script."

param(
    [string]$EnvFile = ".env.local",
    [string]$Address = "127.0.0.1",
    [int]$Port = 8501
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:STREAMLIT_SERVER_RUN_ON_SAVE = "true"
$env:STREAMLIT_CLIENT_TOOLBAR_MODE = "minimal"

Push-Location $repoRoot
try {
    & (Join-Path $repoRoot "scripts\build_agent_history_component.ps1") -RepoRoot $repoRoot
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    $env:PAGEINDEX_AGENT_HISTORY_COMPONENT = "on"
    & uv run --frozen --no-sync python -m pageindex_environment.launcher agent `
        --env-file $EnvFile --repo-root $repoRoot --address $Address --port $Port
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

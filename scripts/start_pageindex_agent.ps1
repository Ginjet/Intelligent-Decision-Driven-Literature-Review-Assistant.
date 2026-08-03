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
    & uv run --frozen --no-sync python -m pageindex_environment.launcher agent `
        --env-file $EnvFile --repo-root $repoRoot --address $Address --port $Port
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

param(
    [string]$EnvFile = ".env.pageindex",
    [string]$BindAddress = "127.0.0.1",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"

Push-Location $repoRoot
try {
    & uv run --frozen --no-sync python -m pageindex_environment.launcher backend `
        --env-file $EnvFile --repo-root $repoRoot --host $BindAddress --port $Port
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$hadSelector = Test-Path Env:PAGEINDEX_ENV_FILE
$previousSelector = $env:PAGEINDEX_ENV_FILE
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"

Remove-Item Env:PAGEINDEX_ENV_FILE -ErrorAction SilentlyContinue
Push-Location $repoRoot
try {
    & uv run --frozen --no-sync python -m examples.react_agent
    exit $LASTEXITCODE
}
finally {
    Pop-Location
    if ($hadSelector) {
        $env:PAGEINDEX_ENV_FILE = $previousSelector
    }
    else {
        Remove-Item Env:PAGEINDEX_ENV_FILE -ErrorAction SilentlyContinue
    }
}

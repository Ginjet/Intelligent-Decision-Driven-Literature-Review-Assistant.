param(
    [switch]$Reset,
    [switch]$SkipBrowser
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:RUF_CACHE_DIR = Join-Path $runtimeRoot "ruff-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest -p no:cacheprovider"

if ($Reset) {
    $demoRuntime = Join-Path $runtimeRoot "demo"
    $demoFixture = Join-Path $repoRoot ".local\scratch\agent-demo-inputs"
    if (Test-Path $demoRuntime) { Remove-Item -LiteralPath $demoRuntime -Recurse -Force }
    if (Test-Path $demoFixture) { Remove-Item -LiteralPath $demoFixture -Recurse -Force }
    uv run --frozen --no-sync python scripts/prepare_agent_demo_data.py --output-root $demoFixture
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

uv run --frozen --no-sync ruff check index_tree pageindex_agent pageindex_environment tests
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Push-Location (Join-Path $repoRoot "pageindex_agent\ui\history_component_frontend")
try {
    $env:npm_config_cache = Join-Path $runtimeRoot "npm-cache"
    $artifactRoot = Join-Path $repoRoot ".local\artifacts\agent-workspace"
    New-Item -ItemType Directory -Force $artifactRoot | Out-Null
    npm run typecheck
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm run build -- --outDir $artifactRoot
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
finally { Pop-Location }

if (-not $SkipBrowser) {
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtimeRoot "playwright-browsers"
    uv run --frozen --no-sync python scripts/verify_agent_workspace_browser.py --frontend-root .local/artifacts/agent-workspace
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
Write-Host "workspace verification: success"

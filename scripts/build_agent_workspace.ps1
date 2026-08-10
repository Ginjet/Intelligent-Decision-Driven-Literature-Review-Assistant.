param(
    [string]$FrontendRoot = "pageindex_agent\ui\history_component_frontend"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$artifactRoot = Join-Path $repoRoot ".local\artifacts\agent-workspace"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:npm_config_cache = Join-Path $runtimeRoot "npm-cache"

New-Item -ItemType Directory -Force $runtimeRoot | Out-Null
New-Item -ItemType Directory -Force $artifactRoot | Out-Null

Push-Location (Join-Path $repoRoot $FrontendRoot)
try {
    npm ci --ignore-scripts --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm run build -- --outDir $artifactRoot
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

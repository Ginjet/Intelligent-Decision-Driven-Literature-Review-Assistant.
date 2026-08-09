param(
    [switch]$Reset,
    [switch]$SkipBrowser,
    [switch]$LiveResearchBrowser,
    [switch]$LiveRecovery,
    [string]$Document,
    [string]$Question = "What fact is established by this document?",
    [string]$Profile
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$runId = Get-Date -Format "yyyyMMddTHHmmss"
$verificationRoot = Join-Path $runtimeRoot "verification\$runId"
New-Item -ItemType Directory -Force $verificationRoot | Out-Null
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:RUF_CACHE_DIR = Join-Path $runtimeRoot "ruff-cache"
$env:PYTEST_ADDOPTS = "--basetemp=.local/runtime/pytest/$runId -p no:cacheprovider"

function Invoke-VerificationStage {
    param(
        [string]$Name,
        [string]$Command,
        [scriptblock]$Action
    )
    $safeName = ($Name -replace "[^A-Za-z0-9_.-]", "_")
    $logPath = Join-Path $verificationRoot "$safeName.log"
    "stage=$Name" | Set-Content -LiteralPath $logPath -Encoding utf8
    "command=$Command" | Add-Content -LiteralPath $logPath -Encoding utf8
    Write-Host "[verify] $Name"
    & $Action *>&1 | Tee-Object -FilePath $logPath -Append
    $exitCode = $LASTEXITCODE
    "exit_code=$exitCode" | Add-Content -LiteralPath $logPath -Encoding utf8
    if ($exitCode -ne 0) {
        throw "Verification stage '$Name' failed with exit code $exitCode. Log: $logPath"
    }
}

if ($Reset) {
    $demoRuntime = Join-Path $runtimeRoot "demo"
    $demoFixture = Join-Path $repoRoot ".local\scratch\agent-demo-inputs"
    if (Test-Path $demoRuntime) { Remove-Item -LiteralPath $demoRuntime -Recurse -Force }
    if (Test-Path $demoFixture) { Remove-Item -LiteralPath $demoFixture -Recurse -Force }
    Invoke-VerificationStage "prepare-fixture" "uv run --frozen --no-sync python scripts/prepare_agent_demo_data.py --output-root .local/scratch/agent-demo-inputs" {
        uv run --frozen --no-sync python scripts/prepare_agent_demo_data.py --output-root $demoFixture
    }
}

Invoke-VerificationStage "ruff" "uv run --frozen --no-sync ruff check index_tree pageindex_agent pageindex_environment tests" {
    uv run --frozen --no-sync ruff check index_tree pageindex_agent pageindex_environment tests
}
Invoke-VerificationStage "pytest" "uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q" {
    uv run --frozen --no-sync pytest tests/pageindex_agent tests/backend -q
}

Push-Location (Join-Path $repoRoot "pageindex_agent\ui\history_component_frontend")
try {
    $env:npm_config_cache = Join-Path $runtimeRoot "npm-cache"
    $artifactRoot = Join-Path $repoRoot ".local\artifacts\agent-workspace"
    New-Item -ItemType Directory -Force $artifactRoot | Out-Null
    Invoke-VerificationStage "frontend-typecheck" "npm run typecheck" { npm run typecheck }
    Invoke-VerificationStage "frontend-build" "npm run build -- --outDir .local/artifacts/agent-workspace" {
        npm run build -- --outDir $artifactRoot
    }
}
finally { Pop-Location }

if (-not $SkipBrowser) {
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtimeRoot "playwright-browsers"
    Invoke-VerificationStage "browser" "uv run --frozen --no-sync python scripts/verify_agent_workspace_browser.py --frontend-root .local/artifacts/agent-workspace" {
        uv run --frozen --no-sync python scripts/verify_agent_workspace_browser.py --frontend-root .local/artifacts/agent-workspace
    }
}
if ($LiveResearchBrowser) {
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtimeRoot "playwright-browsers"
    Invoke-VerificationStage "live-dual-query-fusion" "uv run --frozen --no-sync python scripts/verify_agent_dual_query_fusion_browser.py --frontend-root .local/artifacts/agent-workspace" {
        uv run --frozen --no-sync python scripts/verify_agent_dual_query_fusion_browser.py --frontend-root .local/artifacts/agent-workspace
    }
}
if ($LiveRecovery) {
    if (-not $Document -or -not (Test-Path -LiteralPath $Document)) {
        throw "-LiveRecovery requires an existing -Document path."
    }
    $profileArgs = if ($Profile) { @("--profile-id", $Profile) } else { @() }
    Invoke-VerificationStage "live-recovery" "uv run --frozen --no-sync python scripts/agentic_rag_smoke.py <document> <question> --recovery" {
        uv run --frozen --no-sync python scripts/agentic_rag_smoke.py $Document $Question --recovery @profileArgs
    }
}
Write-Host "workspace verification: success (logs: $verificationRoot)"

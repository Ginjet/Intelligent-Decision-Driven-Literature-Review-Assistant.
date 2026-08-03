param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
)

$ErrorActionPreference = "Stop"
$frontendRoot = Join-Path $RepoRoot "pageindex_agent\ui\history_component_frontend"
$nodeModulesRoot = Join-Path $frontendRoot "node_modules"
$distEntry = Join-Path $frontendRoot "dist\index.html"
$npmCache = Join-Path $RepoRoot ".local\runtime\npm-cache"
$npmRegistry = if ($env:PAGEINDEX_NPM_REGISTRY) {
    $env:PAGEINDEX_NPM_REGISTRY
} else {
    "https://registry.npmmirror.com"
}

if (-not (Test-Path (Join-Path $frontendRoot "package.json"))) {
    throw "History component package.json is missing: $frontendRoot"
}

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "npm is required to build the Agent history component. Install Node.js first."
}

$inputs = @(
    Get-ChildItem -Path $frontendRoot -Recurse -File |
        Where-Object {
            $_.FullName -notlike "$nodeModulesRoot\*" -and
            $_.FullName -notlike "$(Join-Path $frontendRoot 'dist')\*"
        }
)
$latestInput = $inputs | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$needsBuild = -not (Test-Path $distEntry)
if (-not $needsBuild -and $null -ne $latestInput) {
    $needsBuild = $latestInput.LastWriteTime -gt (Get-Item $distEntry).LastWriteTime
}

if (-not $needsBuild) {
    Write-Host "History component build is up to date."
    exit 0
}

New-Item -ItemType Directory -Force $npmCache | Out-Null
$env:npm_config_cache = $npmCache

Push-Location $frontendRoot
try {
    if (-not (Test-Path $nodeModulesRoot)) {
        & npm.cmd ci --registry=$npmRegistry
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
    }
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
finally {
    Pop-Location
}

Write-Host "Built Agent history component: $distEntry"

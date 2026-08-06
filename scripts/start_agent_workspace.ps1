param(
    [string]$EnvFile = ".env.local",
    [string]$BindAddress = "127.0.0.1",
    [int]$BackendPort = 8000,
    [int]$Port = 8501,
    [switch]$NoAutoStartOllama
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$logRoot = Join-Path $runtimeRoot "workspace"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:PAGEINDEX_AGENT_FRONTEND_DIR = Join-Path $repoRoot ".local\artifacts\agent-workspace"
New-Item -ItemType Directory -Force $logRoot | Out-Null

function Assert-PortFree([int]$PortNumber) {
    $connection = Get-NetTCPConnection -LocalPort $PortNumber -State Listen -ErrorAction SilentlyContinue
    if ($connection) { throw "Port $PortNumber is already in use." }
}

Assert-PortFree $BackendPort
Assert-PortFree $Port

$backendArgs = @(
    "run", "--frozen", "--no-sync", "python", "-m", "pageindex_environment.launcher", "backend",
    "--env-file", $EnvFile, "--repo-root", $repoRoot, "--host", $BindAddress, "--port", $BackendPort
)
if ($NoAutoStartOllama) { $backendArgs += "--no-auto-start-ollama" }
$gatewayArgs = @(
    "run", "--frozen", "--no-sync", "python", "-m", "pageindex_environment.launcher", "workspace",
    "--env-file", $EnvFile, "--repo-root", $repoRoot, "--address", $BindAddress, "--port", $Port
)

$backendLog = Join-Path $logRoot "pageindex-backend.log"
$backendErrorLog = Join-Path $logRoot "pageindex-backend.error.log"
$gatewayLog = Join-Path $logRoot "agent-gateway.log"
$gatewayErrorLog = Join-Path $logRoot "agent-gateway.error.log"
$backend = $null
$gateway = $null
try {
    $backend = Start-Process -FilePath "uv" -ArgumentList $backendArgs -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput $backendLog -RedirectStandardError $backendErrorLog -PassThru
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try { $health = Invoke-RestMethod -Uri "http://$BindAddress`:$BackendPort/health" -TimeoutSec 2; if ($health) { break } } catch { }
        if ($backend.HasExited) { throw "PageIndex backend exited before becoming ready. See $backendLog" }
        Start-Sleep -Milliseconds 500
    }
    $gateway = Start-Process -FilePath "uv" -ArgumentList $gatewayArgs -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput $gatewayLog -RedirectStandardError $gatewayErrorLog -PassThru
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try { $health = Invoke-RestMethod -Uri "http://$BindAddress`:$Port/health" -TimeoutSec 2; if ($health) { break } } catch { }
        if ($gateway.HasExited) { throw "Agent gateway exited before becoming ready. See $gatewayLog" }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "Agent workspace: http://$BindAddress`:$Port/"
    Write-Host "PageIndex backend: http://$BindAddress`:$BackendPort/"
    Write-Host "Logs: $logRoot"
    Wait-Process -Id $gateway.Id
}
finally {
    if ($gateway -and -not $gateway.HasExited) { Stop-Process -Id $gateway.Id -Force -ErrorAction SilentlyContinue }
    if ($backend -and -not $backend.HasExited) { Stop-Process -Id $backend.Id -Force -ErrorAction SilentlyContinue }
}

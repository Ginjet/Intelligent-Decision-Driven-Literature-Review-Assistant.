param(
    [string]$EnvFile = ".env.local",
    [string]$BindAddress = "127.0.0.1",
    [int]$BackendPort = 8000,
    [int]$Port = 8501,
    [switch]$NoAutoStartOllama,
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$logRoot = Join-Path $runtimeRoot "workspace"
$buildScript = Join-Path $PSScriptRoot "build_agent_workspace.ps1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:PAGEINDEX_AGENT_FRONTEND_DIR = Join-Path $repoRoot ".local\artifacts\agent-workspace"
New-Item -ItemType Directory -Force $logRoot | Out-Null

function Stop-ProcessTree([int]$ProcessId) {
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $ProcessId" -ErrorAction SilentlyContinue
    foreach ($child in $children) {
        Stop-ProcessTree -ProcessId ([int]$child.ProcessId)
    }
    Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
}

function Clear-LocalPort([int]$PortNumber) {
    $processIds = @(
        Get-NetTCPConnection -LocalPort $PortNumber -State Listen -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique
    )
    foreach ($processId in $processIds) {
        $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
        if ($process) {
            Write-Host "Stopping listener on port $PortNumber (PID ${processId}: $($process.ProcessName))."
            Stop-ProcessTree -ProcessId ([int]$processId)
        }
    }
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        $remaining = @(Get-NetTCPConnection -LocalPort $PortNumber -State Listen -ErrorAction SilentlyContinue)
        if (-not $remaining) { return }
        Start-Sleep -Milliseconds 250
    }
    throw "Port $PortNumber is still in use after stopping its listener."
}

function Wait-Endpoint([string]$Uri, [System.Diagnostics.Process]$Process, [string]$ServiceName) {
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try {
            $response = Invoke-WebRequest -Uri $Uri -TimeoutSec 2 -UseBasicParsing
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) { return }
        } catch { }
        if ($Process.HasExited) { throw "$ServiceName exited before becoming ready." }
        Start-Sleep -Milliseconds 500
    }
    throw "$ServiceName did not become ready at $Uri."
}

Clear-LocalPort $BackendPort
Clear-LocalPort $Port

if (-not $SkipBuild) {
    & pwsh -NoLogo -NoProfile -File $buildScript -FrontendRoot "pageindex_agent\ui\history_component_frontend"
    if ($LASTEXITCODE -ne 0) { throw "Agent workspace frontend build failed." }
}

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
    Wait-Endpoint -Uri "http://$BindAddress`:$BackendPort/openapi.json" -Process $backend -ServiceName "PageIndex backend"
    $gateway = Start-Process -FilePath "uv" -ArgumentList $gatewayArgs -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput $gatewayLog -RedirectStandardError $gatewayErrorLog -PassThru
    Wait-Endpoint -Uri "http://$BindAddress`:$Port/health" -Process $gateway -ServiceName "Agent workspace"
    Write-Host "Agent workspace: http://$BindAddress`:$Port/"
    Write-Host "PageIndex backend: http://$BindAddress`:$BackendPort/"
    Write-Host "Logs: $logRoot"
    Wait-Process -Id $gateway.Id
}
finally {
    if ($gateway -and -not $gateway.HasExited) { Stop-ProcessTree -ProcessId $gateway.Id }
    if ($backend -and -not $backend.HasExited) { Stop-ProcessTree -ProcessId $backend.Id }
}

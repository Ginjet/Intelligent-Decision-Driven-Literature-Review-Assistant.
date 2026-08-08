param(
    [string]$EnvFile = ".env.local",
    [string]$BindAddress = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$NoAutoStartOllama
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"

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

Push-Location $repoRoot
try {
    Clear-LocalPort $Port
    $launcherArgs = @(
        "run", "--frozen", "--no-sync", "python", "-m",
        "pageindex_environment.launcher", "backend",
        "--env-file", $EnvFile,
        "--repo-root", $repoRoot,
        "--host", $BindAddress,
        "--port", $Port
    )
    if ($NoAutoStartOllama) {
        $launcherArgs += "--no-auto-start-ollama"
    }
    & uv @launcherArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

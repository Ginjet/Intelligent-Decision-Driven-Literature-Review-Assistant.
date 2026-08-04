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

Push-Location $repoRoot
try {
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

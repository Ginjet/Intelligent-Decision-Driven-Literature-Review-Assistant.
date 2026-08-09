# Thin Windows wrapper for the question-reference rewrite CLI.

param(
    [ValidateSet("preflight", "run", "status", "publish")]
    [string]$Command = "preflight",
    [string]$RunId = "",
    [string]$Config = "",
    [string]$Profile = "opencode-deepseek-v4-flash",
    [string]$Dataset = "reference/test/rag_eval_llm_adjudicated_gold_115.json",
    [string]$Manifest = "reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json",
    [string]$OutputRoot = ".local/agent-runs/question-reference-rewrite",
    [string]$CaseIds = "",
    [string]$ArchiveDir = "",
    [string]$Readme = "reference/test/README.md",
    [int]$Workers = 0,
    [switch]$DryRun,
    [switch]$RetryUnresolved
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONPYCACHEPREFIX = Join-Path $runtimeRoot "pycache"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"
$env:RUFF_CACHE_DIR = Join-Path $runtimeRoot "ruff-cache"

# The project venv may hold a broken/locked jiter extension while backend or
# gateway processes are running. Prefer the pinned override copy when present.
$jiterFix = Join-Path $runtimeRoot "ragas\jiter-fix"
if (Test-Path $jiterFix) {
    if ($env:PYTHONPATH) {
        $env:PYTHONPATH = "$jiterFix;$env:PYTHONPATH"
    }
    else {
        $env:PYTHONPATH = $jiterFix
    }
}

Push-Location $repoRoot
try {
    $base = @(
        "run", "--frozen", "--no-sync",
        "python", "-m", "evaluation.question_reference.cli",
        "--profile", $Profile,
        "--dataset", $Dataset,
        "--manifest", $Manifest,
        "--output-root", $OutputRoot
    )
    if ($Config) { $base += @("--config", $Config) }
    if ($RunId) { $base += @("--run-id", $RunId) }

    switch ($Command) {
        "preflight" {
            & uv @($base + @("preflight"))
        }
        "run" {
            $args = @($base + @("run"))
            if ($DryRun) { $args += "--dry-run" }
            if ($RetryUnresolved) { $args += "--retry-unresolved" }
            $args += @("--workers", $Workers)
            if ($CaseIds) { $args += @("--case-ids", $CaseIds) }
            & uv @args
        }
        "status" {
            & uv @($base + @("status"))
        }
        "publish" {
            $args = @($base + @("publish"))
            if ($ArchiveDir) { $args += @("--archive-dir", $ArchiveDir) }
            if ($Readme) { $args += @("--readme", $Readme) }
            & uv @args
        }
        default { throw "Unknown command: $Command" }
    }
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

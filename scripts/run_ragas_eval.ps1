# Thin Windows wrapper for the Ragas evaluation CLI.
# Only creates .local paths and forwards to `python -m evaluation.cli`;
# it contains no evaluation logic. Real paid runs are explicit: preflight must
# pass before Agent collection starts, and full baselines are not run by default.

param(
    [ValidateSet("Preflight", "Smoke", "Full", "ScoreOnly", "Resume")]
    [string]$Step = "Preflight",
    [string]$RunId = "",
    [string]$Config = "config/ragas-evaluation.toml",
    [string]$Profile = "opencode_go_smoke",
    [string]$EnvFile = ".env.evaluation",
    [string]$Dataset = "reference/test/rag_eval_llm_adjudicated_gold_115.json",
    [string]$Manifest = "reference/test/rag_eval_llm_adjudicated_gold_115_manifest.json",
    [string]$CorpusRoot = "reference/test",
    [string]$OutputRoot = ".local/artifacts/ragas",
    [string]$CaseIds = "",
    [string]$EvaluatorModel = "",
    [switch]$SkipPreflight,
    [switch]$KeepServices,
    [switch]$OverwriteScore
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runtimeRoot = Join-Path $repoRoot ".local\runtime"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:UV_CACHE_DIR = Join-Path $runtimeRoot "uv-cache"

# The project venv may hold a broken/locked jiter extension (e.g. while the
# backend/gateway processes still run with the old .pyd loaded).  Evaluation
# needs instructor -> jiter, so prefer the pinned override copy when present.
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
    New-Item -ItemType Directory -Force -Path (Join-Path $repoRoot ".local\artifacts\ragas") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $repoRoot ".local\runtime\ragas") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $repoRoot ".local\scratch\ragas") | Out-Null

    $base = @("run", "--frozen", "--no-sync", "--group", "evaluation", "python", "-m", "evaluation.cli")

    switch ($Step) {
        "Preflight" {
            $args = @($base + @(
                "preflight",
                "--config", $Config,
                "--env-file", $EnvFile,
                "--profile", $Profile
            ))
            if ($EvaluatorModel) { $args += @("--evaluator-model", $EvaluatorModel) }
            & uv @args
        }
        "Smoke" {
            $ids = if ($CaseIds) { $CaseIds } else { "Q0001,Q0085,Q0103,Q0010" }
            $args = @($base + @(
                "run",
                "--config", $Config,
                "--env-file", $EnvFile,
                "--profile", $Profile,
                "--dataset", $Dataset,
                "--manifest", $Manifest,
                "--corpus-root", $CorpusRoot,
                "--output-root", $OutputRoot
            ))
            if ($RunId) { $args += @("--run-id", $RunId) }
            foreach ($id in ($ids -split ",")) {
                if ($id) { $args += @("--case-id", $id) }
            }
            if ($EvaluatorModel) { $args += @("--evaluator-model", $EvaluatorModel) }
            if ($SkipPreflight) { $args += "--skip-preflight" }
            if ($KeepServices) { $args += "--keep-services" }
            & uv @args
        }
        "Full" {
            $args = @($base + @(
                "run",
                "--config", $Config,
                "--env-file", $EnvFile,
                "--profile", $Profile,
                "--dataset", $Dataset,
                "--manifest", $Manifest,
                "--corpus-root", $CorpusRoot,
                "--output-root", $OutputRoot
            ))
            if ($RunId) { $args += @("--run-id", $RunId) }
            if ($EvaluatorModel) { $args += @("--evaluator-model", $EvaluatorModel) }
            if ($SkipPreflight) { $args += "--skip-preflight" }
            if ($KeepServices) { $args += "--keep-services" }
            & uv @args
        }
        "ScoreOnly" {
            if (-not $RunId) { throw "ScoreOnly requires -RunId" }
            $args = @($base + @(
                "score",
                "--config", $Config,
                "--env-file", $EnvFile,
                "--profile", $Profile,
                "--dataset", $Dataset,
                "--run", $RunId,
                "--output-root", $OutputRoot
            ))
            if ($EvaluatorModel) { $args += @("--evaluator-model", $EvaluatorModel) }
            if ($OverwriteScore) { $args += "--overwrite-score" }
            & uv @args
        }
        "Resume" {
            if (-not $RunId) { throw "Resume requires -RunId" }
            $args = @($base + @(
                "collect",
                "--dataset", $Dataset,
                "--manifest", $Manifest,
                "--corpus-root", $CorpusRoot,
                "--run-id", $RunId,
                "--output-root", $OutputRoot
            ))
            if ($CaseIds) {
                foreach ($id in ($CaseIds -split ",")) {
                    if ($id) { $args += @("--case-id", $id) }
                }
            }
            if ($KeepServices) { $args += "--keep-services" }
            & uv @args
        }
        default { throw "Unknown step: $Step" }
    }
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

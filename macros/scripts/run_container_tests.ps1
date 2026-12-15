***REMOVED***# scripts/run_container_tests.ps1 — Run full pytest suite inside test-runner container
# Connects to real Postgres (macros_test) and Redis (db 1) on the docker internal network.
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
$composeFile = Join-Path $projectRoot "docker-compose.yml"

Write-Host "=== Running Full Test Suite inside test-runner (macros_test + Redis db 1) ==="
docker compose -f $composeFile --profile core --profile test run --rm test-runner

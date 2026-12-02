<#
.SYNOPSIS
    scripts/set_paper_profile.ps1 — Switch Macros paper trading capital profile.

.DESCRIPTION
    Phase 4i Item 16:
    Configures paper profile for 10k or 25k equity.
    Updates START_CAPITAL_INR, DAILY_LOSS_LIMIT_INR, EQUITY_FLOOR_INR in .env.
    Optionally resets paper database state (trades, positions, equity_snapshots).
    Idempotent. Safe for paper trading only.

.PARAMETER Profile
    Profile to switch to: "10k" or "25k".

.PARAMETER ResetState
    If specified, clears paper trades, positions, and equity_snapshots in PostgreSQL and Redis.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("10k", "25k")]
    [string]$Profile,

    [switch]$ResetState
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$EnvFile = Join-Path $RepoRoot ".env"

if (-not (Test-Path $EnvFile)) {
    Write-Error "No .env file found at $EnvFile"
}

Write-Host "=== Macros Capital Profile Switcher ===" -ForegroundColor Cyan
Write-Host "Target Profile: $Profile"

if ($Profile -eq "10k") {
    $StartCap = "10000.0"
    $LossLimit = "1000.0"
    $Floor = "8000.0"
} elseif ($Profile -eq "25k") {
    $StartCap = "25000.0"
    $LossLimit = "2500.0"
    $Floor = "20000.0"
}

Write-Host "Parameters to set:"
Write-Host "  START_CAPITAL_INR    = $StartCap"
Write-Host "  DAILY_LOSS_LIMIT_INR = $LossLimit"
Write-Host "  EQUITY_FLOOR_INR     = $Floor"

# Read existing .env and print BEFORE
$lines = Get-Content $EnvFile
Write-Host "`nBEFORE (.env):" -ForegroundColor Yellow
$lines | Where-Object { $_ -match "^(START_CAPITAL_INR|DAILY_LOSS_LIMIT_INR|EQUITY_FLOOR_INR)=" } | ForEach-Object { Write-Host "  $_" }

function Set-EnvVar($contentLines, $varName, $newVal) {
    $found = $false
    $out = @()
    foreach ($line in $contentLines) {
        if ($line -match "^$varName=") {
            $out += "$varName=$newVal"
            $found = $true
        } else {
            $out += $line
        }
    }
    if (-not $found) {
        $out += "$varName=$newVal"
    }
    return $out
}

$lines = Set-EnvVar $lines "START_CAPITAL_INR" $StartCap
$lines = Set-EnvVar $lines "DAILY_LOSS_LIMIT_INR" $LossLimit
$lines = Set-EnvVar $lines "EQUITY_FLOOR_INR" $Floor

Set-Content -Path $EnvFile -Value $lines -Encoding UTF8
Write-Host "`nAFTER (.env):" -ForegroundColor Green
(Get-Content $EnvFile) | Where-Object { $_ -match "^(START_CAPITAL_INR|DAILY_LOSS_LIMIT_INR|EQUITY_FLOOR_INR)=" } | ForEach-Object { Write-Host "  $_" }

if ($ResetState) {
    Write-Host "`nResetting paper database state..." -ForegroundColor Yellow
    # Reset postgres tables in macros db
    docker exec -i macros-postgres-1 psql -U macros -d macros -c @"
        TRUNCATE TABLE positions CASCADE;
        TRUNCATE TABLE trades CASCADE;
        TRUNCATE TABLE equity_snapshots CASCADE;
        TRUNCATE TABLE viability_observations CASCADE;
        TRUNCATE TABLE strategy_decisions CASCADE;
        TRUNCATE TABLE orders CASCADE;
"@
    # Reset redis paper keys
    docker exec -i macros-redis-1 redis-cli --no-auth-warning -a $env:REDIS_PASSWORD EVAL @"
        local keys = redis.call('keys', 'macros:paper:*')
        for i=1,#keys do
            redis.call('del', keys[i])
        end
        return #keys
"@ 0
    Write-Host "[OK] Paper state reset complete." -ForegroundColor Green
}

Write-Host "`nProfile switch complete: $Profile profile configured." -ForegroundColor Green

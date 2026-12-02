#!/usr/bin/env bash
# scripts/set_paper_profile.sh — Switch Macros paper trading capital profile.
# Phase 4i Item 16.
# Usage: ./scripts/set_paper_profile.sh [10k|25k] [--reset-state]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$REPO_ROOT/.env"

PROFILE="${1:-}"
RESET_STATE="${2:-}"

if [[ "$PROFILE" != "10k" && "$PROFILE" != "25k" ]]; then
    echo "Usage: $0 [10k|25k] [--reset-state]"
    exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
    echo "Error: $ENV_FILE not found"
    exit 1
fi

echo "=== Macros Capital Profile Switcher ==="
echo "Target Profile: $PROFILE"

if [[ "$PROFILE" == "10k" ]]; then
    START_CAP="10000.0"
    LOSS_LIMIT="1000.0"
    FLOOR="8000.0"
elif [[ "$PROFILE" == "25k" ]]; then
    START_CAP="25000.0"
    LOSS_LIMIT="2500.0"
    FLOOR="20000.0"
fi

echo "Parameters to set:"
echo "  START_CAPITAL_INR    = $START_CAP"
echo "  DAILY_LOSS_LIMIT_INR = $LOSS_LIMIT"
echo "  EQUITY_FLOOR_INR     = $FLOOR"

echo "BEFORE (.env):"
grep -E "^(START_CAPITAL_INR|DAILY_LOSS_LIMIT_INR|EQUITY_FLOOR_INR)=" "$ENV_FILE" | sed 's/^/  /' || true

# Update .env idempotently using sed
sed -i "s/^START_CAPITAL_INR=.*/START_CAPITAL_INR=$START_CAP/" "$ENV_FILE" || echo "START_CAPITAL_INR=$START_CAP" >> "$ENV_FILE"
sed -i "s/^DAILY_LOSS_LIMIT_INR=.*/DAILY_LOSS_LIMIT_INR=$LOSS_LIMIT/" "$ENV_FILE" || echo "DAILY_LOSS_LIMIT_INR=$LOSS_LIMIT" >> "$ENV_FILE"
sed -i "s/^EQUITY_FLOOR_INR=.*/EQUITY_FLOOR_INR=$FLOOR/" "$ENV_FILE" || echo "EQUITY_FLOOR_INR=$FLOOR" >> "$ENV_FILE"

echo "AFTER (.env):"
grep -E "^(START_CAPITAL_INR|DAILY_LOSS_LIMIT_INR|EQUITY_FLOOR_INR)=" "$ENV_FILE" | sed 's/^/  /' || true
echo "[OK] .env updated successfully."

if [[ "$RESET_STATE" == "--reset-state" ]]; then
    echo "Resetting paper state in database..."
    docker exec -i macros-postgres-1 psql -U macros -d macros -c \
        "TRUNCATE TABLE positions, trades, equity_snapshots, viability_observations, strategy_decisions, orders CASCADE;"
    echo "[OK] Paper database state reset."
fi

echo "Profile switch complete: $PROFILE profile configured."

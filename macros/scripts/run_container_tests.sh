#!/usr/bin/env bash
# scripts/run_container_tests.sh — Run full pytest suite inside test-runner container
# Connects to real Postgres (macros_test) and Redis (db 1) on the docker internal network.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

echo "=== Running Full Test Suite inside test-runner (macros_test + Redis db 1) ==="
docker compose -f "$PROJECT_ROOT/docker-compose.yml" --profile core --profile test run --rm test-runner

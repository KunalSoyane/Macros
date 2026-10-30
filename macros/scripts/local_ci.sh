#!/usr/bin/env bash
# scripts/local_ci.sh — run the full CI gate locally before pushing
# Usage: bash scripts/local_ci.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPT_DIR/.."

cd "$ROOT"

echo "==> [1/4] ruff lint"
ruff check .

echo "==> [2/4] ruff format check"
ruff format --check .

echo "==> [3/4] mypy"
mypy config.py core/ risk_guard/ exec/ dashboard/ login/

echo "==> [4/4] pytest"
pytest -x -v

echo ""
echo "✓ All local CI checks passed."

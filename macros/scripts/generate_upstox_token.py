"""
macros/scripts/generate_upstox_token.py — Daily Upstox automated token generator.

Usage:
    python -m scripts.generate_upstox_token
    python -m scripts.generate_upstox_token --force
"""

from __future__ import annotations

import argparse
import sys
from login.upstox_login import run_login, FLAG_FILE_PATH


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate daily Upstox access token.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force fresh login even if flag file shows today is already completed.",
    )
    args = parser.parse_args()

    if args.force and FLAG_FILE_PATH.exists():
        try:
            FLAG_FILE_PATH.unlink()
            print("Flag file cleared. Forcing fresh login...")
        except Exception as exc:
            print(f"Warning: could not delete flag file: {exc}")

    try:
        token = run_login(paper_mode_fallback=False)
        print("\n✅ Token active and verified.")
    except Exception as exc:
        print(f"\n❌ Login failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

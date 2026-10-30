"""
scripts/update_upstox_ip.py — Standalone Upstox Developer Static IP Slot Updater.

Inspects Primary and Secondary IP slots at account.upstox.com/developer/apps/static-ips.
Updates the eligible slot honoring the Upstox 7-day cooldown rule.

Usage:
    python -m scripts.update_upstox_ip
    python -m scripts.update_upstox_ip --force
"""

from __future__ import annotations

import argparse
import sys
from login.upstox_ip_updater import run_standalone_ip_update


def main() -> None:
    parser = argparse.ArgumentParser(description="Update Upstox Developer Static IP.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force IP slot inspection and update regardless of day or current IP state.",
    )
    args = parser.parse_args()

    print("Checking Upstox Developer Static IP slots...")
    run_standalone_ip_update(force=args.force)


if __name__ == "__main__":
    main()

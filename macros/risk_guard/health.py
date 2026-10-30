"""risk_guard/health.py — health check for docker compose HEALTHCHECK."""

from __future__ import annotations

import sys
import urllib.request


def main() -> None:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=3.0) as resp:
            if resp.status == 200:
                sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        _ = exc  # health check failure — exit(1) below
    sys.exit(1)


if __name__ == "__main__":
    main()

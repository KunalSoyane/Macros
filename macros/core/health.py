"""core/health.py — health check for docker compose HEALTHCHECK."""

import sys


def main() -> None:
    """Exit 0 if core is alive."""
    # Phase 0: just signal alive.
    # Phase 1+: check DB and Redis connections.
    sys.exit(0)


if __name__ == "__main__":
    main()

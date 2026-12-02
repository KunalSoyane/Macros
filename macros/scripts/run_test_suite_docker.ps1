# Run the full Macros test suite inside the test-runner container with real Postgres (macros_test),
# real Redis (db 1), pytest-asyncio, and Docker socket access (0 skips).
$ErrorActionPreference = "Stop"
$sha = (git rev-parse HEAD)
docker compose -f macros/docker-compose.yml --profile core --profile test build --build-arg GIT_SHA=$sha test-runner
docker compose -f macros/docker-compose.yml --profile core --profile test run --rm test-runner

FROM python:3.12-slim

ARG GIT_SHA=unknown
LABEL build.git-sha=${GIT_SHA}

# Run as non-root
RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

# Install deps from lock file first (layer cache)
COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[dev]" 2>/dev/null || pip install --no-cache-dir -e .

# Copy source
COPY core/ ./core/
COPY login/ ./login/
COPY risk_guard/ ./risk_guard/
COPY exec/ ./exec/
COPY kronos/ ./kronos/
COPY utils/ ./utils/
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY config.py ./

ENV TZ=Asia/Kolkata

USER macros

CMD ["python", "-m", "core.main"]

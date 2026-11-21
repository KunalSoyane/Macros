FROM python:3.12-slim

ARG GIT_SHA=unknown
LABEL build.git-sha=${GIT_SHA}

# Run as non-root (uid 1000)
RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

# Install deps (torch, transformers, accelerate from pyproject.toml optional deps)
COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[kronos]" 2>/dev/null || pip install --no-cache-dir -e .

# Copy source
COPY kronos/ ./kronos/
COPY core/ ./core/
COPY config.py ./

USER macros

EXPOSE 8001

CMD ["python", "-m", "kronos.service"]

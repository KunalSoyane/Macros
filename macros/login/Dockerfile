FROM python:3.12-slim

# Selenium needs Chrome; install in login container only
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium chromium-driver \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[login]" 2>/dev/null || pip install --no-cache-dir -e .

COPY login/ ./login/
COPY config.py ./

USER macros

CMD ["python", "-m", "login.upstox_login"]

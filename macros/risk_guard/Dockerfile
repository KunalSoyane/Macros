FROM python:3.12-slim

ARG GIT_SHA=unknown
LABEL build.git-sha=${GIT_SHA}

RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[dev]" 2>/dev/null || pip install --no-cache-dir -e .

COPY risk_guard/ ./risk_guard/
COPY core/__init__.py ./core/__init__.py
COPY core/data/ ./core/data/
COPY login/ ./login/
COPY utils/ ./utils/
COPY config.py ./

ENV TZ=Asia/Kolkata

USER macros

CMD ["python", "-m", "risk_guard.main"]

FROM python:3.12-slim

ARG GIT_SHA=unknown
LABEL build.git-sha=${GIT_SHA}

RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[dev]" 2>/dev/null || pip install --no-cache-dir -e .

COPY exec/ ./exec/
COPY risk_guard/ ./risk_guard/
COPY core/ ./core/
COPY login/ ./login/
COPY utils/ ./utils/
COPY migrations/ ./migrations/
COPY config.py ./

ENV TZ=Asia/Kolkata

RUN chown -R macros:macros /app

USER macros

CMD ["python", "-m", "exec.main"]

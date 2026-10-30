FROM python:3.12-slim

RUN groupadd -r macros && useradd -r -g macros -u 1000 macros

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir -e ".[dev]" 2>/dev/null || pip install --no-cache-dir -e .

COPY dashboard/ ./dashboard/
COPY core/ ./core/
COPY risk_guard/ ./risk_guard/
COPY utils/ ./utils/
COPY config.py ./

ENV TZ=Asia/Kolkata

USER macros

EXPOSE 8080

CMD ["uvicorn", "dashboard.app:app", "--host", "0.0.0.0", "--port", "8080"]

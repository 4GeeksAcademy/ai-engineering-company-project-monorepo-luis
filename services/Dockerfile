FROM python:3.12-slim AS base

WORKDIR /app
RUN pip install --no-cache-dir uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
ENV PREFECT_HOME=/tmp/prefect

COPY services/api/pyproject.toml services/api/uv.lock ./services/api/
RUN uv sync --locked --no-dev --no-install-project --project services/api

RUN useradd --create-home --uid 10001 app
COPY --chown=app:app services/api/ ./services/api/
COPY --chown=app:app services/reporting/ ./services/reporting/
COPY --chown=app:app services/telemetry/ ./services/telemetry/
COPY --chown=app:app services/celery_app.py ./services/celery_app.py
COPY --chown=app:app packages/incident_analyzer/ ./packages/incident_analyzer/
COPY --chown=app:app data/pipelines/ ./data/pipelines/
COPY --chown=app:app docs/telemetry/event-schemas.json ./docs/telemetry/event-schemas.json
RUN mkdir -p /app/services/api/data /var/lib/nexova/tasks \
    && chown app:app /app/services/api/data /var/lib/nexova/tasks

USER app
EXPOSE 8000
CMD ["uvicorn", "services.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]


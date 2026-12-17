FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY orchestrator ./orchestrator
COPY pyproject.toml README.md ./
RUN chown -R appuser:appgroup /app

USER appuser
ENTRYPOINT ["python", "-m", "orchestrator.cli"]
CMD ["--help"]

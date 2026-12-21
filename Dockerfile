# syntax=docker/dockerfile:1
# Stdlib-only API + dashboard. No dependencies to install.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
RUN useradd --create-home --uid 10001 appuser
WORKDIR /app
COPY orchestrator ./orchestrator
COPY scripts/health_check.py ./scripts/health_check.py
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD-SHELL python scripts/health_check.py --url "http://127.0.0.1:${PORT:-8000}/health"
# Hosts such as Render inject PORT; bind 0.0.0.0 so the platform can route.
CMD ["sh", "-c", "exec python -m orchestrator.api --host 0.0.0.0 --port ${PORT:-8000}"]

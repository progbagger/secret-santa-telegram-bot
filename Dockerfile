FROM python:3.14-slim-trixie AS python

FROM python AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.21 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

FROM python
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENV POLLING_HEALTH_FILE=/tmp/bot-polling-ready

COPY --from=build /app/.venv ./.venv
COPY alembic.ini ./
COPY migrations ./migrations

USER 10001:10001
HEALTHCHECK --interval=3s --timeout=2s --start-period=45s --retries=3 \
  CMD ["python", "-c", "import os, time; raise SystemExit(time.time() - os.stat(os.environ['POLLING_HEALTH_FILE']).st_mtime > 30)"]
CMD ["secret-santa-telegram-bot"]

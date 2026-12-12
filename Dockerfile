# One shared Python image for the API, agent worker, mock enterprise APIs, the six MCP
# servers and db-init. Each Compose service picks its own start command.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /srv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --group dev

COPY app ./app
COPY servers ./servers
COPY domains ./domains
COPY mock_api ./mock_api
COPY db ./db
COPY tests ./tests
COPY evals ./evals

# Pre-fetch local model files used by the agent (VAD / turn-detector fallback).
RUN python -m app.agent download-files || echo "no model files to download"

RUN useradd --create-home --uid 10001 finserve && chown -R finserve /srv
USER finserve

# syntax=docker/dockerfile:1
# One image for every app service (loader, mcp, api, ui); docker-compose picks the command.
# Layout follows uv's Docker guide: dependencies in their own cached layer, then the project.

FROM python:3.12-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/

ENV UV_NO_DEV=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies only (changes rarely -> cached layer).
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

# The project itself.
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked

ENV PATH="/app/.venv/bin:$PATH"

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 app
USER app

CMD ["python", "-m", "ops_sql_agent.mcp_server", "--transport", "streamable-http", "--host", "0.0.0.0"]

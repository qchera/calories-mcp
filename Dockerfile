# calories-mcp HTTP server image (stage B on the Hetzner VPS, D4). Runbook: docs/deploy/hetzner.md.
# No secrets in the image: CALORIES_MCP_TOKEN and USDA_FDC_API_KEY come from an env_file at run
# time; the SQLite database lives in the /data directory, bind-mounted from the host.
#
# Pattern: uv's multi-stage Docker guide (https://docs.astral.sh/uv/guides/integration/docker/),
# non-editable install, only the venv is copied into the runtime stage, no uv at run time.
# Same approach and pinned versions as garmin-mcp's Dockerfile (D3); no code is shared.

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie

FROM ${PYTHON_IMAGE} AS builder
# uv 0.13.x, matching the uv_build>=0.13.10,<0.14 build backend in pyproject.toml.
COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first (cached layer while only the code changes).
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-editable --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable


FROM ${PYTHON_IMAGE}
# UID/GID 10002, not garmin-mcp's 10001: the two projects' processes cannot read each other's
# files on the shared host. /data is a directory (not the db file): SQLite in WAL mode creates
# calories.db-wal and calories.db-shm next to the database, so the whole directory is writable.
RUN groupadd --system --gid 10002 calories \
    && useradd --system --uid 10002 --gid 10002 --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin calories \
    && install -d -o 10002 -g 10002 -m 700 /data

COPY --from=builder /app/.venv /app/.venv

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CALORIES_MCP_DB=/data/calories.db \
    CALORIES_MCP_HOST=127.0.0.1 \
    CALORIES_MCP_PORT=8000

USER 10002:10002

# /health needs no token and returns no data. Python, because the slim image has no curl.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('CALORIES_MCP_PORT', '8000')}/health\", timeout=4)"]

ENTRYPOINT ["calories-mcp", "--http"]

# syntax=docker/dockerfile:1.7

FROM python:3.11-slim-bookworm AS builder

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    build-essential \
    pkg-config \
    libhdf5-dev \
    curl \
    wget \
    git \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

COPY pyproject.toml uv.lock ./
COPY src/qdash/api/pyproject.toml src/qdash/api/pyproject.toml
COPY clients/python/pyproject.toml clients/python/pyproject.toml
COPY clients/python/README.md clients/python/README.md
COPY sdks/python/pyproject.toml sdks/python/pyproject.toml
COPY sdks/python/README.md sdks/python/README.md
COPY sdks/plugin-python/pyproject.toml sdks/plugin-python/pyproject.toml
COPY sdks/plugin-python/README.md sdks/plugin-python/README.md
COPY plugins/qdash-qubex/pyproject.toml plugins/qdash-qubex/pyproject.toml
COPY plugins/qdash-qubex/README.md plugins/qdash-qubex/README.md
COPY plugins/qdash-qubex-emulator/pyproject.toml plugins/qdash-qubex-emulator/pyproject.toml
COPY plugins/qdash-qubex-emulator/README.md plugins/qdash-qubex-emulator/README.md
COPY plugins/qdash-slack/pyproject.toml plugins/qdash-slack/pyproject.toml
COPY plugins/qdash-slack/README.md plugins/qdash-slack/README.md
COPY src/qdash/workflow/pyproject.toml src/qdash/workflow/pyproject.toml
# hatchling writes the .pth of an editable install only for a package that holds a file, and
# the plugin sources are copied after uv sync so that editing them keeps its layer cached. An
# empty __init__.py stands in for each package; the image copies the real one to the same path,
# where the .pth in the virtual environment points.
RUN for package in qdash-qubex/src/qdash_qubex qdash-qubex-emulator/src/qdash_qubex_emulator \
    qdash-slack/src/qdash_slack; do \
    mkdir -p "plugins/${package}" && touch "plugins/${package}/__init__.py"; \
    done
# Extras of qdash-api to install. Build with --build-arg API_UV_EXTRAS="" for an API that
# serves only database-only custom backends and ships without the Qubex and Slack plugins.
ARG API_UV_EXTRAS="--extra qubex --extra slack"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --package qdash-api --no-dev ${API_UV_EXTRAS}
# External plugins to add to the image, as space-separated pip requirement specs such as
# "my-lab-plugin==1.2.0 git+https://github.com/example/qdash-lab.git@v1.0.0". They install as
# regular wheels into the virtual environment, so they need no source copy below.
ARG API_EXTRA_PLUGINS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${API_EXTRA_PLUGINS}" ]; then \
    uv pip install --python /app/.venv/bin/python ${API_EXTRA_PLUGINS}; \
    fi

FROM python:3.11-slim-bookworm

WORKDIR /app

# Install git for GitPython operations
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv /app/.venv

ENV VIRTUAL_ENV=/app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# The image carries the source, the SDK's qdash/calibration and the plugin SDK's
# qdash/plugin_sdk (picked up by the qdash namespace package from /app/sdk), the
# qdash-qubex, qdash-qubex-emulator, and qdash-slack plugins, and the default config, so it runs
# without the repository. The development compose.yaml bind-mounts the same paths over these
# copies.
COPY src/qdash /app/qdash
COPY sdks/python/src/qdash/calibration /app/sdk/qdash/calibration
COPY sdks/plugin-python/src/qdash/plugin_sdk /app/sdk/qdash/plugin_sdk
# The workspace plugins sit where their editable installs in the virtual environment point,
# so their entry points resolve without a PYTHONPATH entry.
COPY plugins/qdash-qubex/src/qdash_qubex /app/plugins/qdash-qubex/src/qdash_qubex
COPY plugins/qdash-qubex-emulator/src/qdash_qubex_emulator /app/plugins/qdash-qubex-emulator/src/qdash_qubex_emulator
COPY plugins/qdash-slack/src/qdash_slack /app/plugins/qdash-slack/src/qdash_slack
COPY config /app/config
# The Agent searches /app/source/qdash when it investigates a failure; the task catalog
# reads custom tasks mounted under it only when CALIB_TASKS_PATH names them, and serves
# the bundled plugin tasks from each plugin's task_catalog.json. A real copy,
# not a symlink: Docker resolves a mount target through a symlink, so compose.yaml's
# read-only mount there would land on /app/qdash instead.
COPY src/qdash /app/source/qdash
RUN mkdir -p /app/logs

WORKDIR /app/qdash/api
ENV PYTHONPATH=/app:/app/sdk:/app/qdash:/app/qdash/api:/app/qdash/dbmodel:/app/qdash/datamodel
ENV QDASH_SOURCE_ROOT=/app/source/qdash
# Written once per deployment by agent-runtime on its first start; mounted read-only here.
ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token

# Production server. Pending database migrations run first, once, before gunicorn
# forks its workers; the port opens only after they succeed. They are in CMD, not an
# ENTRYPOINT, so one-off commands (`docker compose run --rm api ...`) skip them.
# compose.yaml replaces it with a reloading development command.
CMD ["sh", "-c", "python -m qdash.dbmodel.migration run --execute && exec gunicorn main:app --workers ${API_WORKERS:-4} --worker-class uvicorn.workers.UvicornWorker --bind :${API_PORT:-5715} --forwarded-allow-ips=*"]

# syntax=docker/dockerfile:1.7

FROM python:3.11-slim-bookworm AS builder

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    build-essential \
    pkg-config \
    libhdf5-dev \
    tzdata \
    curl \
    libcairo2-dev \
    cmake \
    wget \
    git \
    libgirepository1.0-dev \
    gobject-introspection \
    gir1.2-gtk-3.0 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Tokyo
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_HTTP_TIMEOUT=300 \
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
# Extras of qdash-workflow to install. Build with --build-arg WORKFLOW_UV_EXTRAS="" for a
# worker that runs only custom backends and must not install Qubex or the Slack plugin.
ARG WORKFLOW_UV_EXTRAS="--extra qubex --extra slack"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --package qdash-workflow --no-dev ${WORKFLOW_UV_EXTRAS}
# External plugins to add to the image, as space-separated pip requirement specs such as
# "my-lab-plugin==1.2.0 git+https://github.com/example/qdash-lab.git@v1.0.0". They install as
# regular wheels into the virtual environment, so they need no source copy below.
ARG WORKFLOW_EXTRA_PLUGINS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${WORKFLOW_EXTRA_PLUGINS}" ]; then \
    uv pip install --python /app/.venv/bin/python ${WORKFLOW_EXTRA_PLUGINS}; \
    fi

FROM python:3.11-slim-bookworm

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
    libhdf5-dev \
    tzdata \
    curl \
    libcairo2 \
    libgirepository-1.0-1 \
    gir1.2-gtk-3.0 \
    git \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Tokyo
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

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
RUN mkdir -p /app/logs

# The worker starts from the workflow directory.
WORKDIR /app/qdash/workflow
ENV PYTHONPATH=/app:/app/sdk:/app/qdash:/app/qdash/workflow:/app/qdash/dbmodel

CMD ["python", "start_worker.py"]

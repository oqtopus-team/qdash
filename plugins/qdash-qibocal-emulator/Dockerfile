# syntax=docker/dockerfile:1.7

# The QDash worker for the qibocal_emulator backend. It builds from this directory alone, so it
# keeps working if the plugin moves to a repository of its own:
#   docker build -t qdash-qibocal-emulator plugins/qdash-qibocal-emulator
# The base is QDash's worker-base image on Python 3.12, which brings QDash core, the plugin SDK,
# and uv; set QDASH_WORKER_BASE to a local build or a pinned tag instead of latest.
ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:latest
FROM ${QDASH_WORKER_BASE}

# The `backend` extra brings qibo, qibolab, and qibocal, which the tasks need to run.
COPY pyproject.toml README.md /tmp/plugin/
COPY src /tmp/plugin/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install "/tmp/plugin[backend]" \
    && rm -rf /tmp/plugin

ENV QDASH_WORKER_ROLE=backend \
    QDASH_WORK_POOL=qibocal-pool

# syntax=docker/dockerfile:1.7

# The QDash worker for the tergite_emulator backend. It builds from this directory alone, so it
# keeps working if the plugin moves to a repository of its own:
#   docker build -t qdash-tergite-emulator plugins/qdash-tergite-emulator
# The `backend` extra needs tergite-tuner, which requires Python 3.13, so the base is QDash's
# worker-base image on Python 3.13; set QDASH_WORKER_BASE to a local build or a pinned tag
# instead of latest.
# The image is linux/amd64 only, also on an arm64 host: quantify-core requires PyQt5, which has
# no Linux arm64 wheels, and the Qblox dummy cluster assembles programs with qblox-instruments'
# bundled q1asm_linux, an x86-64 binary.
ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py313:latest
# hadolint ignore=DL3029
FROM --platform=linux/amd64 ${QDASH_WORKER_BASE}

COPY pyproject.toml README.md /tmp/plugin/
COPY src /tmp/plugin/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install "/tmp/plugin[backend]" \
    && rm -rf /tmp/plugin

ENV QDASH_WORKER_ROLE=backend \
    QDASH_WORK_POOL=tergite-pool

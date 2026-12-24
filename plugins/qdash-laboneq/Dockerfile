# syntax=docker/dockerfile:1.7

# The QDash worker for the laboneq backend. It builds from this directory alone, so it keeps
# working if the plugin moves to a repository of its own:
#   docker build -t qdash-laboneq-worker plugins/qdash-laboneq
# The base is QDash's worker-base image on Python 3.12, which brings QDash core, the plugin SDK,
# and uv; set QDASH_WORKER_BASE to a local build or a pinned tag instead of latest.
ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:latest
FROM ${QDASH_WORKER_BASE}

# The `backend` extra brings laboneq and laboneq-applications, which the tasks need to run.
# One of their transitive dependencies still builds with pkg_resources, which setuptools 75
# removed, so the build environment is pinned below it.
COPY pyproject.toml README.md /tmp/plugin/
COPY src /tmp/plugin/src
RUN --mount=type=cache,target=/root/.cache/uv \
    echo "setuptools<75" > /tmp/build-constraints.txt \
    && uv pip install --build-constraints /tmp/build-constraints.txt "/tmp/plugin[backend]" \
    && rm -rf /tmp/plugin /tmp/build-constraints.txt

# The emulation demo's plugins.yaml points at these paths.
COPY examples /opt/qdash-laboneq/examples

ENV QDASH_WORKER_ROLE=backend \
    QDASH_WORK_POOL=laboneq-pool

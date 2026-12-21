# syntax=docker/dockerfile:1.7

# The QDash worker for the qblox backend. It builds from this directory alone, so it keeps
# working if the plugin moves to a repository of its own:
#   docker build -t qdash-qblox-worker plugins/qdash-qblox
# The base is QDash's worker-base image on Python 3.12, which brings QDash core, the plugin SDK,
# and uv; set QDASH_WORKER_BASE to a local build or a pinned tag instead of latest.
ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:latest
FROM ${QDASH_WORKER_BASE}

# A quantum device made of BasicTransmonElement needs Qblox's qblox-applications package, which
# is not on PyPI. Pass a requirement for the release your lab uses to bake it in, for example:
#   --build-arg QBLOX_APPLICATIONS_SPEC="qblox-applications @ git+https://<host>/qblox-applications.git@<ref>"
# Left empty, the image has qblox-scheduler and qblox-instruments only, which is enough for
# dummy mode with dummy_cluster: false.
ARG QBLOX_APPLICATIONS_SPEC=""

# The `backend` extra brings qblox-scheduler and qblox-instruments, which the tasks need to run.
COPY pyproject.toml README.md /tmp/plugin/
COPY src /tmp/plugin/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install "/tmp/plugin[backend]" ${QBLOX_APPLICATIONS_SPEC:+"$QBLOX_APPLICATIONS_SPEC"} \
    && rm -rf /tmp/plugin

ENV QDASH_WORKER_ROLE=backend \
    QDASH_WORK_POOL=qblox-pool

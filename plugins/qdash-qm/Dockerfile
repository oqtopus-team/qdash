# syntax=docker/dockerfile:1.7

# The QDash worker for the qm backend. It builds from this directory alone, so it keeps working
# if the plugin moves to a repository of its own:
#   docker build -t qdash-qm-worker plugins/qdash-qm
# The base is QDash's worker-base image on Python 3.12, which brings QDash core, the plugin SDK,
# and uv; set QDASH_WORKER_BASE to a local build or a pinned tag instead of latest.
ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:latest
FROM ${QDASH_WORKER_BASE}

# A QuAM state built with quam-builder (FixedFrequencyQuam, FluxTunableQuam) also needs
# quam-builder, which is not on PyPI. Pass a requirement for the release the state was built
# with to bake it in, for example:
#   --build-arg QUAM_BUILDER_SPEC="quam-builder @ git+https://github.com/qua-platform/quam-builder.git@<ref>"
# Left empty, the image has qm-qua and QuAM only.
ARG QUAM_BUILDER_SPEC=""

# The `backend` extra brings qm-qua and QuAM, which the tasks need to run.
COPY pyproject.toml README.md /tmp/plugin/
COPY src /tmp/plugin/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install "/tmp/plugin[backend]" ${QUAM_BUILDER_SPEC:+"$QUAM_BUILDER_SPEC"} \
    && rm -rf /tmp/plugin

ENV QDASH_WORKER_ROLE=backend \
    QDASH_WORK_POOL=qm-pool

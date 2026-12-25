# syntax=docker/dockerfile:1.7

# Wheel-based QDash images (preview). Every role installs same-commit wheels of qdash,
# qdash-sdk, qdash-plugin-sdk, and the workspace plugins into /app/.venv, with every
# third-party package pinned to uv.lock, so imports resolve from site-packages and the image
# needs neither PYTHONPATH entries nor a source copy. Targets:
#   api          the API server; the qubex manifests without the qubex library
#   worker-base  the worker without workspace plugins; the base of a custom backend's image
#   worker       worker-base with the workspace plugins and the qubex library (default)
# src/qdash/api/Dockerfile and src/qdash/workflow/Dockerfile stay the production images
# until this file replaces them; compose.wheel.yaml runs these images in the development stack.

# Python of every stage. QDash supports 3.11 to 3.13; uv.lock resolves for each of them, and
# UV_PYTHON_DOWNLOADS=0 makes uv use the image's own interpreter.
ARG PYTHON_VERSION=3.11

FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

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
    git \
    libgirepository1.0-dev \
    gobject-introspection \
    gir1.2-gtk-3.0 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_HTTP_TIMEOUT=300 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

# requirements: what each role installs, exported from uv.lock. For a role, <role>.txt pins
# the third-party packages with their hashes, and <role>.workspace lists the workspace
# projects it needs by their path, which is also their directory under /wheels. Only the
# project files are copied, so a source change keeps these layers cached.
FROM builder AS requirements

COPY pyproject.toml uv.lock hatch_build.py README.md ./
COPY clients/python/pyproject.toml clients/python/README.md clients/python/
COPY sdks/python/pyproject.toml sdks/python/README.md sdks/python/
COPY sdks/plugin-python/pyproject.toml sdks/plugin-python/README.md sdks/plugin-python/
COPY plugins/qdash-qubex/pyproject.toml plugins/qdash-qubex/README.md plugins/qdash-qubex/
COPY plugins/qdash-qubex-emulator/pyproject.toml plugins/qdash-qubex-emulator/README.md plugins/qdash-qubex-emulator/
COPY plugins/qdash-slack/pyproject.toml plugins/qdash-slack/README.md plugins/qdash-slack/
COPY src/qdash/api/pyproject.toml src/qdash/api/pyproject.toml
COPY src/qdash/workflow/pyproject.toml src/qdash/workflow/pyproject.toml

# export_role <role> <uv export arguments>: write /requirements/<role>.txt and .workspace.
COPY <<'EOF' /usr/local/bin/export-role
#!/bin/sh
set -eu
role="$1"
shift
mkdir -p /requirements
uv export --locked --no-dev --no-emit-workspace --no-header --no-annotate --quiet \
    --output-file "/requirements/${role}.txt" "$@"
uv export --locked --no-dev --no-editable --no-hashes --no-header --no-annotate --quiet "$@" \
    | sed -n -e 's|^\.$|.|p' -e 's|^\./||p' > "/requirements/${role}.workspace"
EOF
RUN chmod +x /usr/local/bin/export-role

# Extras of the qdash distribution for the API: qubex adds the qdash-qubex and
# qdash-qubex-emulator manifests without their backend extra, so the API never installs the
# qubex library. Build with --build-arg API_UV_EXTRAS="" for an API that serves only
# database-only custom backends.
ARG API_UV_EXTRAS="--extra qubex --extra slack"
RUN export-role api --package qdash ${API_UV_EXTRAS}
RUN export-role worker-base --package qdash
# Extras of the qdash distribution for the worker image; qubex also adds the backend extra of
# qdash-qubex, the qubex library its backend and tasks drive. Build with
# --build-arg WORKFLOW_UV_EXTRAS="" for a worker that runs only custom backends.
ARG WORKFLOW_UV_EXTRAS="--extra qubex --extra slack"
RUN backend=""; \
    case " ${WORKFLOW_UV_EXTRAS} " in \
    *" --extra qubex "*) backend="--package qdash-qubex --extra backend" ;; \
    esac; \
    export-role worker --package qdash ${WORKFLOW_UV_EXTRAS} ${backend}

# wheels: one wheel per workspace project, in /wheels/<project path>/. The qdash, qdash-sdk,
# and qdash-plugin-sdk versions come from git tags, which the build context does not carry;
# pass the release with --build-arg QDASH_VERSION=1.13.0. Unset, the version is the
# qdash-plugin-sdk floor of qdash's requirement with a +local label (1.12.3+local), which
# satisfies that requirement and marks a build that is not a release.
# The UI is not bundled: Caddy serves it in the Docker stack.
FROM builder AS wheels

COPY pyproject.toml uv.lock hatch_build.py README.md LICENSE ./
COPY config/app config/app
COPY config/domain config/domain
COPY src src
COPY sdks/python sdks/python
COPY sdks/plugin-python sdks/plugin-python
COPY plugins/qdash-qubex plugins/qdash-qubex
COPY plugins/qdash-qubex-emulator plugins/qdash-qubex-emulator
COPY plugins/qdash-slack plugins/qdash-slack
ARG QDASH_VERSION=""
RUN --mount=type=cache,target=/root/.cache/uv \
    version="${QDASH_VERSION}"; \
    if [ -z "${version}" ]; then \
    version="$(python -c 'import re, tomllib; deps = tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]; (floor,) = [m.group(1) for d in deps if (m := re.fullmatch(r"qdash-plugin-sdk>=([0-9.]+)", d.replace(" ", "")))]; print(floor + "+local")')" \
    || exit 1; \
    fi; \
    echo "QDash wheel version: ${version}"; \
    for project in . sdks/python sdks/plugin-python plugins/qdash-qubex \
    plugins/qdash-qubex-emulator plugins/qdash-slack; do \
    SETUPTOOLS_SCM_PRETEND_VERSION="${version}" \
    uv build --wheel --out-dir "/wheels/${project}" "${project}" || exit 1; \
    done

# install-role <role>: install a role's locked third-party packages, then its wheels. Both
# install without dependency resolution, so nothing outside uv.lock and this commit enters.
FROM builder AS installer

COPY <<'EOF' /usr/local/bin/install-role
#!/bin/sh
set -eu
role="$1"
uv pip install --no-deps --requirement "/requirements/${role}.txt"
set --
while read -r project; do
    set -- "$@" /wheels/"${project}"/*.whl
done < "/requirements/${role}.workspace"
uv pip install --no-deps "$@"
EOF
RUN chmod +x /usr/local/bin/install-role \
    && uv venv /app/.venv
ENV VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

FROM installer AS api-builder

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,from=requirements,source=/requirements,target=/requirements \
    --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    install-role api
# External plugins to add to the image, as space-separated pip requirement specs such as
# "my-lab-plugin==1.2.0 git+https://github.com/example/qdash-lab.git@v1.0.0".
ARG API_EXTRA_PLUGINS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${API_EXTRA_PLUGINS}" ]; then \
    uv pip install ${API_EXTRA_PLUGINS}; \
    fi \
    && uv pip check --python /app/.venv/bin/python

FROM installer AS worker-base-builder

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,from=requirements,source=/requirements,target=/requirements \
    --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    install-role worker-base \
    && uv pip check --python /app/.venv/bin/python

FROM python:${PYTHON_VERSION}-slim-bookworm AS api

WORKDIR /app

# git for GitPython operations.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=api-builder /app/.venv /app/.venv

ENV VIRTUAL_ENV=/app/.venv
ENV PATH="/app/.venv/bin:$PATH"

COPY config /app/config
# The Agent searches /app/source/qdash when it investigates a failure; nothing imports it.
COPY src/qdash /app/source/qdash
RUN mkdir -p /app/logs

ENV QDASH_SOURCE_ROOT=/app/source/qdash
# Written once per deployment by agent-runtime on its first start; mounted read-only here.
ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token

# Pending database migrations run first, once, before gunicorn forks its workers. They are in
# CMD, not an ENTRYPOINT, so one-off commands (`docker compose run --rm api ...`) skip them.
CMD ["sh", "-c", "python -m qdash.dbmodel.migration run --execute && exec gunicorn qdash.api.main:app --workers ${API_WORKERS:-4} --worker-class uvicorn.workers.UvicornWorker --bind :${API_PORT:-5715} --forwarded-allow-ips=*"]

# worker-base: QDash core, the SDKs, and the default config without the workspace plugins.
# A custom backend's image starts FROM it and installs its plugin with `uv pip install`
# (VIRTUAL_ENV selects the environment); qdash-plugin-sdk is already installed, so the plugin's
# requirement on it resolves here instead of from PyPI.
FROM python:${PYTHON_VERSION}-slim-bookworm AS worker-base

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

COPY --from=worker-base-builder /app/.venv /app/.venv
# The virtual environment has no pip; plugin images install with uv.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

ENV VIRTUAL_ENV=/app/.venv
ENV PATH="/app/.venv/bin:$PATH"

COPY config /app/config
RUN mkdir -p /app/logs

CMD ["qdash", "worker", "start"]

# worker: the default worker image, worker-base with the workspace plugins that
# WORKFLOW_UV_EXTRAS selects. Packages worker-base already holds are left as they are.
FROM worker-base AS worker

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,from=requirements,source=/requirements,target=/requirements \
    --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    --mount=type=bind,from=installer,source=/usr/local/bin/install-role,target=/usr/local/bin/install-role \
    UV_COMPILE_BYTECODE=1 UV_HTTP_TIMEOUT=300 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 \
    install-role worker
# External plugins to add to the image, as space-separated pip requirement specs.
ARG WORKFLOW_EXTRA_PLUGINS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${WORKFLOW_EXTRA_PLUGINS}" ]; then \
    UV_LINK_MODE=copy uv pip install ${WORKFLOW_EXTRA_PLUGINS}; \
    fi \
    && uv pip check --python /app/.venv/bin/python

CMD ["qdash", "worker", "start"]

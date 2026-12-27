# syntax=docker/dockerfile:1.7

# The QDash API and worker images. Every role installs same-commit wheels of qdash-app,
# qdash-sdk, qdash-plugin-sdk, and the workspace plugins into /app/.venv, with every
# third-party package pinned to uv.lock, so imports resolve from site-packages and the image
# needs neither PYTHONPATH entries nor a source copy. Targets, with the GHCR image each one
# publishes (.github/scripts/image-catalog.json):
#   api          qdash-api: the API server; the qubex manifest without the
#                qubex library
#   worker-base  qdash-worker-base: the worker without workspace plugins; the base of a
#                custom backend's image
#   worker       qdash-workflow: worker-base with the workspace plugins and the qubex library
#                (default)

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

# Extras of the qdash-app distribution for the API: qubex adds the qdash-qubex manifest and
# emulator the qdash-qubex-emulator manifest, both without their worker extra, so the API
# never installs the qubex library. Build with --build-arg API_UV_EXTRAS="" for an API that
# serves only database-only custom backends.
# Source Compose builds opt in with the same backend name the services receive.
ARG QDASH_DEFAULT_BACKEND=""
ARG API_UV_EXTRAS="--extra qubex --extra slack"
# API_UV_EXTRAS is a list of uv options, so it is word-split on purpose.
# hadolint ignore=SC2086
RUN if [ "${QDASH_DEFAULT_BACKEND}" = qubex_emulator ]; then API_UV_EXTRAS="${API_UV_EXTRAS} --extra emulator"; fi; \
    export-role api --package qdash-app ${API_UV_EXTRAS} \
    && export-role worker-base --package qdash-app
# Extras of the qdash-app distribution for the worker image; qubex and emulator also add the
# worker extra of their plugin, the qubex library its backend and tasks drive. Build with
# --build-arg WORKFLOW_UV_EXTRAS="" for a worker that runs only custom backends.
ARG WORKFLOW_UV_EXTRAS="--extra qubex --extra slack"
# WORKFLOW_UV_EXTRAS and backend are lists of uv options, so they are word-split on purpose.
# hadolint ignore=SC2086
RUN if [ "${QDASH_DEFAULT_BACKEND}" = qubex_emulator ]; then WORKFLOW_UV_EXTRAS="${WORKFLOW_UV_EXTRAS} --extra emulator"; fi; \
    backend=""; \
    case " ${WORKFLOW_UV_EXTRAS} " in \
    *" --extra qubex "*) backend="--package qdash-qubex --extra worker" ;; \
    esac; \
    case " ${WORKFLOW_UV_EXTRAS} " in \
    *" --extra emulator "*) backend="${backend} --package qdash-qubex-emulator --extra worker" ;; \
    esac; \
    export-role worker --package qdash-app ${WORKFLOW_UV_EXTRAS} ${backend}

# core-wheels: the qdash-app, qdash-sdk, and qdash-plugin-sdk wheels, in /wheels/<project path>/.
# Their versions come from git tags, which the build context does not carry; pass the release
# as a PEP 440 version with --build-arg QDASH_VERSION=1.13.0 (publish-images.yml passes the
# release or beta, such as 1.13.1b42). Unset, the version is the qdash-plugin-sdk floor of
# qdash-app's requirement with a +local label (1.12.3b0+local), which satisfies that requirement
# and marks a build that is not a release.
# The UI is not bundled: Caddy serves it in the Docker stack.
FROM builder AS core-wheels

COPY pyproject.toml uv.lock hatch_build.py README.md LICENSE ./
COPY config/agent config/agent
COPY config/app config/app
COPY config/caddy/Caddyfile config/caddy/Caddyfile.common config/caddy/
COPY config/domain config/domain
COPY src src
COPY sdks/python sdks/python
COPY sdks/plugin-python sdks/plugin-python
ARG QDASH_VERSION=""
RUN --mount=type=cache,target=/root/.cache/uv \
    version="${QDASH_VERSION}"; \
    if [ -z "${version}" ]; then \
    version="$(python -c 'import re, tomllib; deps = tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]; (floor,) = [m.group(1) for d in deps if (m := re.fullmatch(r"qdash-plugin-sdk>=([0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?)", d.replace(" ", "")))]; print(floor + "+local")')" \
    || exit 1; \
    fi; \
    echo "QDash wheel version: ${version}"; \
    for project in . sdks/python sdks/plugin-python; do \
    SETUPTOOLS_SCM_PRETEND_VERSION="${version}" \
    uv build --wheel --out-dir "/wheels/${project}" "${project}" || exit 1; \
    done

# wheels: core-wheels and one wheel per workspace plugin, which carries its own version.
# worker-base installs from core-wheels only, so a plugin source change leaves it unchanged.
FROM core-wheels AS wheels

COPY plugins/qdash-qubex plugins/qdash-qubex
COPY plugins/qdash-qubex-emulator plugins/qdash-qubex-emulator
COPY plugins/qdash-slack plugins/qdash-slack
RUN --mount=type=cache,target=/root/.cache/uv \
    for project in plugins/qdash-qubex plugins/qdash-qubex-emulator plugins/qdash-slack; do \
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
    --mount=type=bind,from=core-wheels,source=/wheels,target=/wheels \
    install-role worker-base \
    && uv pip check --python /app/.venv/bin/python

# worker-builder: worker-base-builder's environment with the workspace plugins and any
# external plugins. It installs with the builder's compiler and headers, because some worker
# dependencies, such as quel_ic_config on linux/arm64, ship no wheel and build from source.
FROM worker-base-builder AS worker-builder

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,from=requirements,source=/requirements,target=/requirements \
    --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    install-role worker
# External plugins to add to the image, as space-separated pip requirement specs.
ARG WORKFLOW_EXTRA_PLUGINS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${WORKFLOW_EXTRA_PLUGINS}" ]; then \
    uv pip install ${WORKFLOW_EXTRA_PLUGINS}; \
    fi \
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

# Pending database migrations run first, once; `qdash` then execs gunicorn, which binds API_PORT
# (default 5715) with API_WORKERS workers (default 4) and logs at API_LOG_LEVEL (default info).
# This is CMD, not an ENTRYPOINT, so one-off commands (`docker compose run --rm api ...`) skip the
# migrations.
CMD ["qdash", "server", "start", "--external", "--no-ui", "--no-banner", "--server", "gunicorn", "--host", "0.0.0.0", "--forwarded-allow-ips", "*"]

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

COPY --from=worker-builder /app/.venv /app/.venv

CMD ["qdash", "worker", "start"]

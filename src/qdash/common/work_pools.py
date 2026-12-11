"""Prefect work pool names shared by the API and the workflow worker.

Every backend runs on the default ``user-flows-pool`` unless its ``plugins.yaml`` entry sets
``work_pool``. A worker started for a custom pool registers its own copies of the
backend-bound system flows, named by :func:`system_deployment_name`, so the API reaches the
pool of a run's backend by deployment name alone.
"""

from __future__ import annotations

import re

DEFAULT_WORK_POOL = "user-flows-pool"
"""The work pool of every backend that does not set ``work_pool``, and of the main worker."""

WORK_POOL_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
"""Lowercase letters, digits, hyphens and underscores, starting with a letter or digit."""

_POOL_SEPARATOR = "--"


def is_valid_work_pool_name(name: str) -> bool:
    """Whether ``name`` is a work pool name QDash accepts."""
    return WORK_POOL_NAME_PATTERN.fullmatch(name) is not None


def system_deployment_name(deployment_name: str, work_pool: str) -> str:
    """The name of a system deployment registered on ``work_pool``.

    The default pool keeps the plain name, so existing deployments and their schedules stay
    where they are; any other pool appends ``--<pool>``. ``deployment_name`` may be the bare
    deployment name or the ``<flow>/<deployment>`` form Prefect reads by.
    """
    if work_pool == DEFAULT_WORK_POOL:
        return deployment_name
    return f"{deployment_name}{_POOL_SEPARATOR}{work_pool}"

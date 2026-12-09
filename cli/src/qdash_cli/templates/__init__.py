"""Copies of ``deploy/compose.yaml`` and ``deploy/.env.example`` bundled with the CLI.

``cli/scripts/sync_templates.py`` refreshes them; a test fails when they drift.
"""

from __future__ import annotations

from importlib.resources import files

COMPOSE_RESOURCE = "compose.yaml"
# Not ".env.example": the repository ignores *.env, and Hatch skips ignored files.
ENV_RESOURCE = "env.example"


def compose_template() -> str:
    """Return the bundled ``compose.yaml``."""
    return files(__name__).joinpath(COMPOSE_RESOURCE).read_text(encoding="utf-8")


def env_template() -> str:
    """Return the bundled ``.env.example``."""
    return files(__name__).joinpath(ENV_RESOURCE).read_text(encoding="utf-8")

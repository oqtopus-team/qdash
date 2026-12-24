"""``qdash server start``: apply pending database migrations, then serve the QDash API.

The API is the FastAPI application ``qdash.api.main:app``, served by uvicorn. It is loaded
by its import string, so it runs from any working directory once ``qdash`` is installed, and
``--reload`` and ``--workers`` start their processes the same way. Migrations run once, in
this process, before uvicorn starts, as the API image runs
``python -m qdash.dbmodel.migration run --execute`` before gunicorn.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_IMPORT_STRING = "qdash.api.main:app"
DEFAULT_HOST = "127.0.0.1"
"""Loopback by default: exposing the API on other interfaces is an explicit choice."""

# src/qdash, the package tree --reload watches instead of the working directory.
_QDASH_PACKAGE_DIR = Path(__file__).resolve().parents[1]

logger = logging.getLogger(__name__)


class ServerOptionsError(ValueError):
    """Options that cannot be combined or are out of range; a usage error."""


@dataclass(frozen=True)
class ServerOptions:
    """How ``qdash server start`` runs the API."""

    host: str = DEFAULT_HOST
    port: int | None = None
    workers: int = 1
    reload: bool = False
    skip_migrations: bool = False


def default_port() -> int:
    """The API port of the QDash settings: ``API_PORT``, else 5715."""
    from qdash.config import Settings

    return Settings().api_port


def run_migrations() -> dict[str, Any]:
    """Apply every pending database migration and return the runner's statistics."""
    from qdash.dbmodel.migration import run_pending_migrations_from_environment

    stats = run_pending_migrations_from_environment(dry_run=False)
    logger.info("Database migrations complete: %s", stats)
    return stats


def uvicorn_options(options: ServerOptions) -> dict[str, Any]:
    """The keyword arguments for ``uvicorn.run``."""
    kwargs: dict[str, Any] = {
        "host": options.host,
        "port": options.port if options.port is not None else default_port(),
    }
    if options.reload:
        kwargs["reload"] = True
        kwargs["reload_dirs"] = [str(_QDASH_PACKAGE_DIR)]
    else:
        kwargs["workers"] = options.workers
    return kwargs


def validate_options(options: ServerOptions) -> None:
    """Raise :class:`ServerOptionsError` for options uvicorn would reject or ignore."""
    if options.workers < 1:
        msg = "--workers must be at least 1"
        raise ServerOptionsError(msg)
    if options.reload and options.workers != 1:
        msg = "--reload runs a single process; it cannot be combined with --workers"
        raise ServerOptionsError(msg)
    if options.port is not None and not 0 < options.port < 65536:
        msg = "--port must be between 1 and 65535"
        raise ServerOptionsError(msg)


def start_server(options: ServerOptions) -> None:
    """Run the migrations unless skipped, then serve the API until uvicorn stops.

    uvicorn handles SIGINT and SIGTERM and shuts down gracefully. A failed migration raises
    before the server starts, so the API never serves a database it has not migrated.
    """
    validate_options(options)
    kwargs = uvicorn_options(options)
    if options.skip_migrations:
        logger.info("Skipping database migrations")
    else:
        run_migrations()

    import uvicorn

    uvicorn.run(APP_IMPORT_STRING, **kwargs)

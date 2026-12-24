"""``qdash server start``: apply pending database migrations, then serve the QDash API.

The API is the FastAPI application ``qdash.api.main:app``, served by uvicorn. It is loaded
by its import string, so it runs from any working directory once ``qdash`` is installed, and
``--reload`` and ``--workers`` start their processes the same way. Migrations run once, in
this process, before uvicorn starts, as the API image runs
``python -m qdash.dbmodel.migration run --execute`` before gunicorn.

When a built web UI is available, the server also serves it from the same origin through
``qdash.runtime.web`` (the UI at ``/``, the API at ``/api``), as Caddy does in the Docker
Compose stack. The UI is the one bundled in the installed wheel or the one ``--ui-dir`` names;
``--no-ui`` serves the API alone, and ``--ui`` makes a missing UI an error.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_IMPORT_STRING = "qdash.api.main:app"
WEB_APP_FACTORY = "qdash.runtime.web:create_web_app_from_environment"
"""The uvicorn factory of the same-origin UI and API; it reads ``QDASH_UI_DIR``."""
DEFAULT_HOST = "127.0.0.1"
"""Loopback by default: exposing the API on other interfaces is an explicit choice."""

# src/qdash, the package tree --reload watches instead of the working directory.
_QDASH_PACKAGE_DIR = Path(__file__).resolve().parents[1]

UI_DIR_ENV = "QDASH_UI_DIR"
"""As in ``qdash.runtime.web``; repeated so option checks import no web code."""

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
    ui: bool | None = None
    """True requires a built UI, False serves the API alone, None serves a UI when found."""
    ui_dir: Path | None = None
    """A built UI directory, such as a checkout's ``ui/dist``, instead of the bundled one."""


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


def resolve_ui_dir(options: ServerOptions) -> Path | None:
    """The built UI directory to serve, or None to serve the API alone.

    Raise :class:`ServerOptionsError` when ``--ui-dir`` holds no built UI, when ``--ui`` finds
    none, or when ``--ui-dir`` is combined with ``--no-ui``.
    """
    from qdash.runtime.web import WEB_DIR, has_built_ui

    if options.ui is False:
        if options.ui_dir is not None:
            msg = "--ui-dir cannot be combined with --no-ui"
            raise ServerOptionsError(msg)
        return None
    if options.ui_dir is not None:
        ui_dir = options.ui_dir.expanduser().resolve()
        if not has_built_ui(ui_dir):
            msg = f"--ui-dir {ui_dir} holds no built UI (index.html is missing)"
            raise ServerOptionsError(msg)
        return ui_dir
    if has_built_ui(WEB_DIR):
        return WEB_DIR
    if options.ui:
        msg = (
            "--ui needs a built UI, but this qdash installation bundles none; "
            "pass --ui-dir (for example ui/dist after `bun run --cwd ui build`)"
        )
        raise ServerOptionsError(msg)
    return None


def start_server(options: ServerOptions) -> None:
    """Run the migrations unless skipped, then serve the API until uvicorn stops.

    uvicorn handles SIGINT and SIGTERM and shuts down gracefully. A failed migration raises
    before the server starts, so the API never serves a database it has not migrated.
    """
    validate_options(options)
    ui_dir = resolve_ui_dir(options)
    kwargs = uvicorn_options(options)
    if options.skip_migrations:
        logger.info("Skipping database migrations")
    else:
        run_migrations()

    import uvicorn

    if ui_dir is None:
        uvicorn.run(APP_IMPORT_STRING, **kwargs)
        return
    # Server processes started by --workers or --reload read the directory from here.
    os.environ[UI_DIR_ENV] = str(ui_dir)
    logger.info("Serving the web UI from %s", ui_dir)
    uvicorn.run(WEB_APP_FACTORY, factory=True, **kwargs)

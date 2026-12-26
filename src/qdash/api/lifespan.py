"""Startup and shutdown of the API process: database, initial admin, and background sweepers."""

import asyncio
import logging
import os
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from qdash.api.db.session import close_db, init_db
from qdash.api.dependencies import get_run_triage_service
from qdash.api.logging_config import setup_logging
from qdash.api.services.admin_bootstrap import AdminStatus, create_admin_with_project
from qdash.api.services.agent.intervention import run_intervention_sweeper
from qdash.api.services.agent.intervention.sweeper import SHUTDOWN_WAIT_SECONDS
from qdash.api.services.calibration_session.lifecycle import run_lifecycle_sweeper

logger = logging.getLogger(__name__)


def create_initial_admin() -> None:
    """Create initial admin user from environment variables if not exists.

    Environment variables:
    - QDASH_ADMIN_USERNAME: Admin username (required)
    - QDASH_ADMIN_PASSWORD: Admin password (required)

    If both are set and the user doesn't exist, creates the admin user
    with a default project.
    """
    admin_username = os.getenv("QDASH_ADMIN_USERNAME", "").strip()
    admin_password = os.getenv("QDASH_ADMIN_PASSWORD")

    if admin_username == "" or admin_password is None or admin_password == "":
        return

    result = create_admin_with_project(
        admin_username,
        admin_password,
        display_name="Administrator",
        project_name=f"{admin_username}'s project",
    )
    if result.status is AdminStatus.EXISTS:
        logger.debug("Initial admin user '%s' already exists", admin_username)
    elif result.status is AdminStatus.CREATED_ELSEWHERE:
        # Another API worker booting on the same empty database created it first.
        logger.debug("Initial admin user '%s' was created by another worker", admin_username)
    else:
        logger.info("Created initial admin user: %s", admin_username)
        logger.info("Created default project for admin: %s", admin_username)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Open the database and start the background sweepers; stop them and close it on exit.

    Parameters
    ----------
    app : FastAPI
        FastAPI application instance

    """
    setup_logging()
    init_db()
    create_initial_admin()
    stop_sweeping = threading.Event()
    sweeper = run_intervention_sweeper(stop=stop_sweeping)
    # Closes automatic calibration sessions whose work ended, including after a crash.
    lifecycle_sweeper = run_lifecycle_sweeper(triage=get_run_triage_service())
    try:
        yield
    finally:
        stop_sweeping.set()
        sweeper.cancel()
        lifecycle_sweeper.cancel()
        # The intervention sweep gets a bounded wait. The lifecycle sweeper bounds its own wait
        # and then records the failure of a cancelled triage claim, so it is awaited to the end:
        # closing the database first would lose that write.
        await asyncio.gather(
            asyncio.wait({sweeper}, timeout=SHUTDOWN_WAIT_SECONDS + 1),
            asyncio.wait({lifecycle_sweeper}),
        )
        close_db()

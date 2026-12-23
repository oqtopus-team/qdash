"""Startup and shutdown of the API process: database, initial admin, and background sweepers."""

import asyncio
import logging
import os
import secrets
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pymongo.errors import DuplicateKeyError

from qdash.api.db.session import close_db, init_db
from qdash.api.dependencies import get_run_triage_service
from qdash.api.lib.auth import get_password_hash
from qdash.api.logging_config import setup_logging
from qdash.api.services.agent.agent_intervention import run_intervention_sweeper
from qdash.api.services.agent.agent_intervention.sweeper import SHUTDOWN_WAIT_SECONDS
from qdash.api.services.calibration_session.lifecycle import run_lifecycle_sweeper
from qdash.api.services.project_service import ProjectService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole, generate_user_id
from qdash.repository.user import MongoUserRepository, UserRecord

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

    user_repo = MongoUserRepository()
    if user_repo.find_by_username(admin_username):
        logger.debug("Initial admin user '%s' already exists", admin_username)
        return

    user = UserRecord(
        user_id=generate_user_id(),
        username=admin_username,
        hashed_password=get_password_hash(admin_password),
        access_token=secrets.token_urlsafe(32),
        display_name="Administrator",
        system_role=SystemRole.ADMIN,
        system_info=SystemInfoModel(),
    )
    try:
        user_repo.insert(user)
    except DuplicateKeyError:
        # Another API worker booting on the same empty database created it first.
        logger.debug("Initial admin user '%s' was created by another worker", admin_username)
        return
    logger.info("Created initial admin user: %s", admin_username)

    project = ProjectService().create_project(
        owner_username=admin_username,
        name=f"{admin_username}'s project",
    )
    user.default_project_id = project.project_id
    user_repo.save(user)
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

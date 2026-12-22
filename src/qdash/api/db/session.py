"""Database session management with dependency injection support."""

import asyncio
import os
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from qdash.api.lib.auth_cache import clear_auth_caches
from qdash.api.middleware.timing import RequestDbTimingListener
from qdash.dbmodel.document_models import document_models
from qdash.dbmodel.initialize import (
    _prepare_flow_indexes,
    _prepare_parameter_version_indexes,
)
from qdash.dbmodel.lookups import clear_lookup_caches
from qdash.dbmodel.odm import init_odm

# Global client and database references
_client: MongoClient[Any] | None = None
_database: Database[Any] | None = None


def get_mongo_client() -> MongoClient[Any]:
    """Get or create MongoDB client.

    Returns
    -------
    MongoClient
        MongoDB client instance

    """
    global _client
    if _client is None:
        mongo_host = os.getenv("MONGO_HOST", "mongo")
        # MONGO_PORT is for host-side port mapping. Inside the Docker network,
        # MongoDB always listens on 27017.
        mongo_port = 27017 if mongo_host == "mongo" else int(os.getenv("MONGO_PORT", "27017"))
        _client = MongoClient(
            mongo_host,
            port=mongo_port,
            username=os.getenv("MONGO_INITDB_ROOT_USERNAME"),
            password=os.getenv("MONGO_INITDB_ROOT_PASSWORD"),
            event_listeners=[RequestDbTimingListener()],
            # Sync routes run their queries on AnyIO's 40 worker threads and the background
            # sweepers add a few more callers; the pool covers them all with headroom.
            maxPoolSize=100,
            maxIdleTimeMS=300_000,
            # Fail a request when MongoDB is unreachable or stalls instead of hanging it on
            # the driver's 30 s selection default and unbounded socket reads.
            serverSelectionTimeoutMS=10_000,
            connectTimeoutMS=10_000,
            socketTimeoutMS=120_000,
            waitQueueTimeoutMS=30_000,
        )
    return _client


def get_database() -> Database[Any]:
    """Get MongoDB database instance.

    Returns
    -------
    Database
        MongoDB database instance

    """
    global _database
    if _database is None:
        db_name = os.getenv("MONGO_DB_NAME", "qdash")
        _database = get_mongo_client()[db_name]
    return _database


def init_db(database: Database[Any] | None = None) -> None:
    """Initialize the ODM with given or default database.

    Parameters
    ----------
    database : Database | None
        Optional database instance. If None, uses default.

    Note
    ----
    If _database is already set (e.g., by set_test_client), this function
    will skip reinitialization to preserve test database settings.
    In test mode (ENV=test), always skip if already initialized.

    """
    global _database
    # Skip if already initialized (preserves test database setting)
    if _database is not None:
        return
    # In test mode, set_test_client should be called before this
    if os.getenv("ENV") == "test":
        return
    db = database or get_database()
    _database = db
    _prepare_flow_indexes(db)
    _prepare_parameter_version_indexes(db)
    init_odm(database=db, document_models=document_models())


def set_test_client(client: MongoClient[Any], db_name: str = "test_db") -> None:
    """Set test MongoDB client (for mongomock).

    Parameters
    ----------
    client : MongoClient
        MongoDB client instance (can be mongomock.MongoClient)
    db_name : str
        Database name to use for testing

    """
    global _client, _database
    _client = client
    _database = client[db_name]
    # Entries read from the previous database must not answer for the new one.
    clear_auth_caches()
    clear_lookup_caches()
    init_odm(database=_database, document_models=document_models())


def close_db() -> None:
    """Close MongoDB connection and reset global state."""
    global _client, _database
    if _client:
        _client.close()
    _client = None
    _database = None


def create_initial_admin() -> None:
    """Create initial admin user from environment variables if not exists.

    Environment variables:
    - QDASH_ADMIN_USERNAME: Admin username (required)
    - QDASH_ADMIN_PASSWORD: Admin password (required)

    If both are set and the user doesn't exist, creates the admin user
    with a default project.
    """
    import logging
    import secrets

    from qdash.api.lib.auth import get_password_hash
    from qdash.api.services.project_service import ProjectService
    from qdash.datamodel.system_info import SystemInfoModel
    from qdash.datamodel.user import SystemRole, generate_user_id
    from qdash.dbmodel.lookups import invalidate_user_lookup
    from qdash.dbmodel.user import UserDocument

    logger = logging.getLogger(__name__)

    admin_username = os.getenv("QDASH_ADMIN_USERNAME", "").strip()
    admin_password = os.getenv("QDASH_ADMIN_PASSWORD")

    if admin_username == "" or admin_password is None or admin_password == "":
        return

    # Check if user already exists
    existing_user = UserDocument.find_one({"username": admin_username}).run()
    if existing_user:
        logger.debug("Initial admin user '%s' already exists", admin_username)
        return

    # Create password hash
    hashed_password = get_password_hash(admin_password)
    access_token = secrets.token_urlsafe(32)

    # Create admin user
    user = UserDocument(
        user_id=generate_user_id(),
        username=admin_username,
        hashed_password=hashed_password,
        access_token=access_token,
        display_name="Administrator",
        system_role=SystemRole.ADMIN,
        system_info=SystemInfoModel(),
    )
    try:
        user.insert()
    except DuplicateKeyError:
        # Another API worker booting on the same empty database created it first.
        logger.debug("Initial admin user '%s' was created by another worker", admin_username)
        return
    invalidate_user_lookup(admin_username)
    logger.info("Created initial admin user: %s", admin_username)

    # Create default project for admin
    service = ProjectService()
    project = service.create_project(
        owner_username=admin_username,
        name=f"{admin_username}'s project",
    )
    user.default_project_id = project.project_id
    user.save()
    logger.info("Created default project for admin: %s", admin_username)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize and close the database connection.

    Parameters
    ----------
    app : FastAPI
        FastAPI application instance

    """
    from qdash.api.dependencies import get_run_triage_service
    from qdash.api.logging_config import setup_logging
    from qdash.api.services.agent_intervention import run_intervention_sweeper
    from qdash.api.services.agent_intervention.sweeper import SHUTDOWN_WAIT_SECONDS
    from qdash.api.services.calibration_session_lifecycle import run_lifecycle_sweeper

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

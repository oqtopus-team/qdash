"""Database session management with dependency injection support."""

import os
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

from qdash.api.lib.auth_cache import clear_auth_caches
from qdash.api.middleware.timing import RequestDbTimingListener
from qdash.dbmodel.document_models import document_models
from qdash.dbmodel.initialize import (
    _prepare_flow_indexes,
    _prepare_parameter_version_indexes,
)
from qdash.dbmodel.mongo_connection import resolve_mongo_connection, resolve_mongo_db_name
from qdash.dbmodel.odm import init_odm
from qdash.dbmodel.plugin_hook_policy import (
    install_hook_delivery_policy,
    invalidate_hook_settings_cache,
)
from qdash.repository.lookups import clear_lookup_caches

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
        # The API sets its own pool below, so QDASH_MONGO_MAX_POOL_SIZE (a worker setting)
        # is not read here.
        connection = resolve_mongo_connection(read_pool_size=False)
        _client = MongoClient(
            connection.host,
            port=connection.port,
            username=connection.username,
            password=connection.password,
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
        _database = get_mongo_client()[resolve_mongo_db_name()]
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
    install_hook_delivery_policy()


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
    invalidate_hook_settings_cache()
    init_odm(database=_database, document_models=document_models())


def close_db() -> None:
    """Close MongoDB connection and reset global state."""
    global _client, _database
    if _client:
        _client.close()
    _client = None
    _database = None

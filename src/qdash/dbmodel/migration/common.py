"""Shared constants, errors, and connection helpers for database migrations."""

from collections.abc import Callable
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

from qdash.common.execution_resources import MIGRATION_EXECUTION_LOCK_PREFIX, MIGRATION_LOCK_LEASE
from qdash.dbmodel.mongo_connection import resolve_mongo_connection

__all__ = [
    "BATCH_SIZE",
    "MIGRATION_EXECUTION_LOCK_PREFIX",
    "MIGRATION_LOCK_LEASE",
    "DatabaseMigration",
    "MigrationError",
]

# Process documents in batches for memory efficiency
BATCH_SIZE = 1000

DatabaseMigration = Callable[[Database[Any], bool], dict[str, Any]]


class MigrationError(Exception):
    """Raised when migration encounters an unrecoverable error."""


def _get_mongo_client() -> MongoClient[Any]:
    """Get MongoDB client for migration; the driver's default pool, as before."""
    connection = resolve_mongo_connection(read_pool_size=False)
    return MongoClient(
        connection.host,
        port=connection.port,
        username=connection.username,
        password=connection.password,
    )

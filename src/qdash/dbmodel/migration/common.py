"""Shared constants, errors, and connection helpers for database migrations."""

import os
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

# Process documents in batches for memory efficiency
BATCH_SIZE = 1000
MIGRATION_LOCK_LEASE = timedelta(minutes=30)

DatabaseMigration = Callable[[Database[Any], bool], dict[str, Any]]


class MigrationError(Exception):
    """Raised when migration encounters an unrecoverable error."""


def _get_mongo_client() -> MongoClient[Any]:
    """Get MongoDB client for migration."""
    host = os.getenv("MONGO_HOST", "mongo")
    port = 27017 if host == "mongo" else int(os.getenv("MONGO_PORT", "27017"))
    return MongoClient(
        host,
        port=port,
        username=os.getenv("MONGO_INITDB_ROOT_USERNAME"),
        password=os.getenv("MONGO_INITDB_ROOT_PASSWORD"),
    )

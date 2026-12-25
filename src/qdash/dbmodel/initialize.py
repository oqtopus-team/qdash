import logging
import os
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import OperationFailure

from qdash.config import get_settings
from qdash.dbmodel.document_models import document_models
from qdash.dbmodel.mongo_connection import (
    MONGO_MAX_POOL_SIZE_ENV,
    resolve_mongo_connection,
    resolve_mongo_db_name,
    resolve_mongo_max_pool_size,
)
from qdash.dbmodel.odm import init_odm

__all__ = [
    "MONGO_MAX_POOL_SIZE_ENV",
    "force_reinitialize",
    "initialize",
    "resolve_mongo_max_pool_size",
]

settings = get_settings()
logger = logging.getLogger(__name__)

# Skip MongoDB connection in test mode - tests set up their own connection
_client: MongoClient[Any] | None = None


def _get_client() -> MongoClient[Any]:
    """Get or create MongoDB client (lazy initialization)."""
    global _client
    if _client is None:
        connection = resolve_mongo_connection()
        options: dict[str, Any] = {}
        if connection.max_pool_size is not None:
            options["maxPoolSize"] = connection.max_pool_size
        _client = MongoClient(
            connection.host,
            port=connection.port,
            username=connection.username,
            password=connection.password,
            **options,
        )
    return _client


# Track if already initialized
_initialized = False


def _prepare_flow_indexes(database: Database[Any]) -> None:
    """Prepare legacy flow indexes before the ODM creates current indexes."""
    collection = database["flows"]
    index_info = collection.index_information()
    legacy_index = index_info.get("project_id_1_name_1")
    if not legacy_index or legacy_index.get("unique") is True:
        return

    duplicates = list(
        collection.aggregate(
            [
                {
                    "$group": {
                        "_id": {"project_id": "$project_id", "name": "$name"},
                        "count": {"$sum": 1},
                        "ids": {"$push": "$_id"},
                    }
                },
                {"$match": {"count": {"$gt": 1}}},
                {"$limit": 5},
            ]
        )
    )
    if duplicates:
        raise RuntimeError(
            "Cannot create unique flow index because duplicate flow names exist "
            f"within a project: {duplicates}"
        )

    try:
        collection.drop_index("project_id_1_name_1")
        logger.info("Dropped legacy non-unique flow index project_id_1_name_1")
    except OperationFailure as exc:
        if exc.code != 27:  # IndexNotFound; another worker may have already dropped it.
            raise


# Versions were numbered per (project, parameter, qid) before they were numbered per chip.
_LEGACY_PARAMETER_VERSION_UNIQUE_INDEX = "project_id_1_parameter_name_1_qid_1_version_1"


def _prepare_parameter_version_indexes(database: Database[Any]) -> None:
    """Drop the chip-unaware unique version index before the ODM creates the chip-scoped one.

    The legacy index rejects a version number that another chip already uses for the same
    qid, so it must go before versions are numbered per chip. Every row that satisfied it
    also satisfies the new index, so creating the new one cannot fail on existing data.
    """
    collection = database["parameter_versions"]
    legacy_index = collection.index_information().get(_LEGACY_PARAMETER_VERSION_UNIQUE_INDEX)
    if not legacy_index or legacy_index.get("unique") is not True:
        return
    try:
        collection.drop_index(_LEGACY_PARAMETER_VERSION_UNIQUE_INDEX)
        logger.info(
            "Dropped legacy parameter version index %s", _LEGACY_PARAMETER_VERSION_UNIQUE_INDEX
        )
    except OperationFailure as exc:
        if exc.code != 27:  # IndexNotFound; another worker may have already dropped it.
            raise


def initialize() -> None:
    """Initialize the repository and create initial data if needed.

    Note
    ----
    In test mode (ENV=test), this function skips initialization as tests
    set up their own database connection via set_test_client().

    """
    global _initialized

    # Skip if already initialized
    if _initialized:
        return

    # Skip in test mode - tests use set_test_client() to configure the database
    if os.getenv("ENV") == "test":
        return

    database = _get_client()[resolve_mongo_db_name()]
    _prepare_flow_indexes(database)
    _prepare_parameter_version_indexes(database)
    init_odm(
        database=database,
        document_models=document_models(),
    )

    _initialized = True


def force_reinitialize() -> None:
    """Force re-initialization of MongoDB connection.

    This is needed in forked subprocess scenarios (e.g., Dask workers with
    processes=True) where the parent process's MongoDB client is not fork-safe.
    The _initialized flag carries over from the parent but the connection is stale.
    """
    global _initialized, _client
    _initialized = False
    _client = None
    initialize()

import logging
import os
import threading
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
from qdash.dbmodel.plugin_hook_policy import install_hook_delivery_policy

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

# Guards ``_client`` and ``_initialized``, so concurrent callers share one client.
_init_lock = threading.Lock()


def _forget_parent_connection() -> None:
    """Make a forked child connect for itself on its next :func:`initialize`.

    The parent's client is not fork-safe, and another parent thread may have held the lock
    during the fork, which nothing in the child would ever release. The documents stay bound
    to the parent's client until that call binds them again.
    """
    global _init_lock, _client, _initialized
    _init_lock = threading.Lock()
    _client = None
    _initialized = False


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_parent_connection)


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


def _initialize_locked() -> None:
    """Connect and bind the documents unless already done; the caller holds ``_init_lock``."""
    global _initialized

    # Skip in test mode - tests use set_test_client() to configure the database
    if _initialized or os.getenv("ENV") == "test":
        return

    database = _get_client()[resolve_mongo_db_name()]
    _prepare_flow_indexes(database)
    _prepare_parameter_version_indexes(database)
    init_odm(
        database=database,
        document_models=document_models(),
    )
    install_hook_delivery_policy()

    _initialized = True


def initialize() -> None:
    """Connect to MongoDB and bind the document models, once per process.

    A forked child does not inherit the connection: its first call opens one of its own.

    Note
    ----
    In test mode (ENV=test), this function skips initialization as tests
    set up their own database connection via set_test_client().

    """
    with _init_lock:
        _initialize_locked()


def force_reinitialize() -> None:
    """Replace this process's MongoDB connection with a new one.

    A forked child does not need this; :func:`initialize` already connects anew there.
    """
    global _initialized, _client
    with _init_lock:
        _initialized = False
        _client = None
        _initialize_locked()

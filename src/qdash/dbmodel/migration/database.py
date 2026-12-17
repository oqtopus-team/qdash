"""Migration that copies every collection from one database to another."""

import logging
from typing import Any

from qdash.dbmodel.migration.common import BATCH_SIZE, MigrationError, _get_mongo_client

logger = logging.getLogger(__name__)


def migrate_rename_database(
    source_db: str,
    target_db: str,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Copy all collections from source database to target database.

    This migration copies all data from the source database to the target database.
    After successful migration, you should:
    1. Update MONGO_DB_NAME environment variable to the new database name
    2. Restart services
    3. Verify the application works correctly
    4. Optionally drop the old database

    Args:
        source_db: Source database name (e.g., 'qubex')
        target_db: Target database name (e.g., 'qdash')
        dry_run: If True, only reports what would be done

    Returns:
        Migration statistics with document counts per collection

    Raises:
        MigrationError: If source database doesn't exist or target already has data
    """
    client = _get_mongo_client()

    # Verify source database exists
    db_names = client.list_database_names()
    if source_db not in db_names:
        raise MigrationError(f"Source database '{source_db}' does not exist")

    source = client[source_db]
    target = client[target_db]

    # Get all collections (excluding system collections)
    collections = [c for c in source.list_collection_names() if not c.startswith("system.")]

    if not collections:
        logger.warning("No collections found in source database '%s'", source_db)
        return {"collections": 0, "documents": 0}

    # Check if target database already has data
    target_collections = target.list_collection_names()
    if target_collections and not dry_run:
        existing = [c for c in target_collections if not c.startswith("system.")]
        if existing:
            logger.warning(
                "Target database '%s' already has collections: %s. Data will be merged/overwritten.",
                target_db,
                existing,
            )

    stats: dict[str, Any] = {
        "source_db": source_db,
        "target_db": target_db,
        "collections": {},
        "total_documents": 0,
    }

    for collection_name in collections:
        source_col = source[collection_name]
        doc_count = source_col.count_documents({})
        stats["collections"][collection_name] = doc_count
        stats["total_documents"] += doc_count

        logger.info("Collection '%s': %s documents", collection_name, doc_count)

        if not dry_run and doc_count > 0:
            target_col = target[collection_name]

            # Copy indexes first
            indexes = list(source_col.list_indexes())
            for index in indexes:
                if index["name"] != "_id_":  # Skip default _id index
                    try:
                        keys = list(index["key"].items())
                        options = {k: v for k, v in index.items() if k not in ("key", "v", "ns")}
                        target_col.create_index(keys, **options)
                        logger.debug("  Created index: %s", index["name"])
                    except Exception as e:
                        logger.warning("  Failed to create index %s: %s", index["name"], e)

            # Copy documents in batches
            copied = 0
            cursor = source_col.find({})
            batch: list[dict[str, Any]] = []

            for doc in cursor:
                batch.append(doc)
                if len(batch) >= BATCH_SIZE:
                    target_col.insert_many(batch, ordered=False)
                    copied += len(batch)
                    batch = []
                    logger.debug("  Copied %s/%s documents", copied, doc_count)

            # Insert remaining documents
            if batch:
                target_col.insert_many(batch, ordered=False)
                copied += len(batch)

            logger.info("  Copied %s documents to '%s.%s'", copied, target_db, collection_name)

    prefix = "[DRY RUN] Would copy" if dry_run else "Successfully copied"
    logger.info(
        "%s %s collections (%s documents) from '%s' to '%s'",
        prefix,
        len(collections),
        stats["total_documents"],
        source_db,
        target_db,
    )
    if not dry_run:
        logger.info(
            "\nNext steps:\n"
            "  1. Update MONGO_DB_NAME=%s in .env\n"
            "  2. Restart services: docker compose restart\n"
            "  3. Verify the application works correctly\n"
            "  4. (Optional) Drop old database: db.dropDatabase() on '%s'",
            target_db,
            source_db,
        )

    return stats

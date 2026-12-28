"""Migrations that repair or remove legacy calibration data fields."""

import logging
from typing import Any

logger = logging.getLogger(__name__)


def migrate_fix_invalid_fidelity(dry_run: bool = True) -> dict[str, Any]:
    """Mark task results with fidelity > 100% as failed.

    Fidelity values exceeding 100% (1.0) indicate measurement or calculation
    errors. This migration finds such records and updates their status to
    'failed' with an appropriate message.

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument

    stats: dict[str, Any] = {
        "total_checked": 0,
        "invalid_found": 0,
        "updated": 0,
        "details": [],
    }

    collection = TaskResultHistoryDocument.get_collection()

    # Find all completed tasks that have fidelity-related output parameters
    # We need to check each document's output_parameters for fidelity > 1.0
    filter_query: dict[str, Any] = {"status": "completed"}

    cursor = collection.find(filter_query)
    invalid_docs: list[dict[str, Any]] = []

    for doc in cursor:
        stats["total_checked"] += 1
        output_params = doc.get("output_parameters", {})

        if not output_params:
            continue

        # Check all parameters containing 'fidelity' in their name
        invalid_params: list[tuple[str, float]] = []
        for param_name, param_data in output_params.items():
            if "fidelity" not in param_name.lower():
                continue

            # Handle both dict format and direct value
            value = param_data.get("value") if isinstance(param_data, dict) else param_data

            if value is not None and isinstance(value, (int, float)) and value > 1.0:
                invalid_params.append((param_name, float(value)))

        if invalid_params:
            invalid_docs.append(
                {
                    "_id": doc["_id"],
                    "task_id": doc.get("task_id", ""),
                    "name": doc.get("name", ""),
                    "qid": doc.get("qid", ""),
                    "invalid_params": invalid_params,
                }
            )

    stats["invalid_found"] = len(invalid_docs)

    if invalid_docs:
        logger.info("Found %s documents with invalid fidelity values:", len(invalid_docs))
        for doc_info in invalid_docs[:10]:  # Show first 10
            params_str = ", ".join(
                f"{name}={value * 100:.2f}%" for name, value in doc_info["invalid_params"]
            )
            logger.info("  - %s (qid=%s): %s", doc_info["name"], doc_info["qid"], params_str)
            stats["details"].append(
                {
                    "task_id": doc_info["task_id"],
                    "name": doc_info["name"],
                    "qid": doc_info["qid"],
                    "invalid_params": {
                        name: f"{value * 100:.2f}%" for name, value in doc_info["invalid_params"]
                    },
                }
            )

        if len(invalid_docs) > 10:
            logger.info("  ... and %s more", len(invalid_docs) - 10)

    if not dry_run and invalid_docs:
        for doc_info in invalid_docs:
            params_str = ", ".join(
                f"{name}={value * 100:.2f}%" for name, value in doc_info["invalid_params"]
            )
            message = f"Fidelity exceeds 100%: {params_str}"

            result = collection.update_one(
                {"_id": doc_info["_id"]},
                {
                    "$set": {
                        "status": "failed",
                        "message": message,
                    }
                },
            )
            if result.modified_count > 0:
                stats["updated"] += 1

        logger.info("Updated %s documents to status='failed'", stats["updated"])

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info("%s %s documents with invalid fidelity values", prefix, stats["invalid_found"])

    return stats


def migrate_remove_best_data(dry_run: bool = True) -> dict[str, int]:
    """Remove best_data field from qubit and coupling collections.

    The best_data field is no longer used as metrics are now calculated
    on-demand at retrieval time instead of being stored.

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.hardware.coupling import CouplingDocument
    from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
    from qdash.dbmodel.hardware.qubit import QubitDocument
    from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument

    stats: dict[str, int] = {
        "qubit": 0,
        "qubit_history": 0,
        "coupling": 0,
        "coupling_history": 0,
    }

    # Field to remove
    fields_to_unset = {"best_data": ""}
    filter_query: dict[str, Any] = {"best_data": {"$exists": True}}

    # Migrate QubitDocument
    collection = QubitDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["qubit"] = count
    logger.info("Found %s qubit documents with best_data", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info("Updated %s qubit documents", result.modified_count)

    # Migrate QubitHistoryDocument
    collection = QubitHistoryDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["qubit_history"] = count
    logger.info("Found %s qubit_history documents with best_data", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info("Updated %s qubit_history documents", result.modified_count)

    # Migrate CouplingDocument
    collection = CouplingDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["coupling"] = count
    logger.info("Found %s coupling documents with best_data", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info("Updated %s coupling documents", result.modified_count)

    # Migrate CouplingHistoryDocument
    collection = CouplingHistoryDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["coupling_history"] = count
    logger.info("Found %s coupling_history documents with best_data", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info("Updated %s coupling_history documents", result.modified_count)

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info("%s documents: %s", prefix, stats)
    return stats


def migrate_slim_execution_history(dry_run: bool = True) -> dict[str, Any]:
    """Remove task_results and calib_data fields from execution_history collection.

    These fields are no longer stored in execution_history:
    - task_results: Now stored in task_result_history collection
    - calib_data: Now stored in qubit/coupling collections

    This migration removes these deprecated fields to reduce document size,
    which is critical for supporting 256+ qubit systems (avoiding MongoDB's
    16MB document limit).

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents and size savings.

    Raises:
        ConnectionError: If database connection cannot be established.
        RuntimeError: If database is not properly initialized.
    """
    from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

    from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument

    stats: dict[str, Any] = {
        "total_documents": 0,
        "with_task_results": 0,
        "with_calib_data": 0,
        "updated": 0,
        "estimated_size_saved_mb": 0.0,
    }

    collection = ExecutionHistoryDocument.get_collection()

    # Verify database connection health
    try:
        # This will raise an exception if the connection is unhealthy
        collection.database.command("ping")
    except (ConnectionFailure, ServerSelectionTimeoutError) as e:
        raise ConnectionError(f"Failed to connect to MongoDB: {e}") from e
    except Exception as e:
        raise RuntimeError(f"Database health check failed: {e}") from e

    # Count total documents
    stats["total_documents"] = collection.count_documents({})
    logger.info("Total execution_history documents: %s", stats["total_documents"])

    # Find documents with task_results field
    task_results_query: dict[str, Any] = {"task_results": {"$exists": True, "$ne": {}}}
    stats["with_task_results"] = collection.count_documents(task_results_query)
    logger.info("Documents with task_results: %s", stats["with_task_results"])

    # Find documents with calib_data field
    calib_data_query: dict[str, Any] = {"calib_data": {"$exists": True, "$ne": {}}}
    stats["with_calib_data"] = collection.count_documents(calib_data_query)
    logger.info("Documents with calib_data: %s", stats["with_calib_data"])

    # Estimate size savings by sampling a few documents
    if stats["with_task_results"] > 0 or stats["with_calib_data"] > 0:
        sample_query: dict[str, Any] = {
            "$or": [
                {"task_results": {"$exists": True, "$ne": {}}},
                {"calib_data": {"$exists": True, "$ne": {}}},
            ]
        }
        sample_docs = list(collection.find(sample_query).limit(10))
        if sample_docs:
            import json

            total_field_size = 0
            for doc in sample_docs:
                if task_results := doc.get("task_results"):
                    total_field_size += len(json.dumps(task_results, default=str))
                if calib_data := doc.get("calib_data"):
                    total_field_size += len(json.dumps(calib_data, default=str))
            avg_size = total_field_size / len(sample_docs)
            affected_docs = max(stats["with_task_results"], stats["with_calib_data"])
            stats["estimated_size_saved_mb"] = round((avg_size * affected_docs) / (1024 * 1024), 2)
            logger.info("Estimated size savings: ~%s MB", stats["estimated_size_saved_mb"])

    # Perform the migration
    if not dry_run:
        # Remove both fields in a single update operation
        update_query: dict[str, Any] = {
            "$or": [
                {"task_results": {"$exists": True}},
                {"calib_data": {"$exists": True}},
            ]
        }
        result = collection.update_many(
            update_query,
            {"$unset": {"task_results": "", "calib_data": ""}},
        )
        stats["updated"] = result.modified_count
        logger.info("Updated %s documents", stats["updated"])

    prefix = "[DRY RUN] Would remove" if dry_run else "Removed"
    logger.info(
        "%s task_results and calib_data from execution_history. Affected: %s documents",
        prefix,
        max(stats["with_task_results"], stats["with_calib_data"]),
    )

    return stats


def migrate_remove_node_edge_info(dry_run: bool = True) -> dict[str, int]:
    """Remove deprecated node_info and edge_info fields from collections.

    These fields were used for UI visualization but are no longer needed:
    - node_info: Removed from qubit and qubit_history collections
    - edge_info: Removed from coupling and coupling_history collections

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.hardware.coupling import CouplingDocument
    from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
    from qdash.dbmodel.hardware.qubit import QubitDocument
    from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument

    stats: dict[str, int] = {
        "qubit": 0,
        "qubit_history": 0,
        "coupling": 0,
        "coupling_history": 0,
    }

    # Remove node_info from QubitDocument
    collection = QubitDocument.get_collection()
    filter_query: dict[str, Any] = {"node_info": {"$exists": True}}
    count = collection.count_documents(filter_query)
    stats["qubit"] = count
    logger.info("Found %s qubit documents with node_info", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"node_info": ""}})
        logger.info("Updated %s qubit documents", result.modified_count)

    # Remove node_info from QubitHistoryDocument
    collection = QubitHistoryDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["qubit_history"] = count
    logger.info("Found %s qubit_history documents with node_info", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"node_info": ""}})
        logger.info("Updated %s qubit_history documents", result.modified_count)

    # Remove edge_info from CouplingDocument
    collection = CouplingDocument.get_collection()
    filter_query = {"edge_info": {"$exists": True}}
    count = collection.count_documents(filter_query)
    stats["coupling"] = count
    logger.info("Found %s coupling documents with edge_info", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"edge_info": ""}})
        logger.info("Updated %s coupling documents", result.modified_count)

    # Remove edge_info from CouplingHistoryDocument
    collection = CouplingHistoryDocument.get_collection()
    count = collection.count_documents(filter_query)
    stats["coupling_history"] = count
    logger.info("Found %s coupling_history documents with edge_info", count)

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"edge_info": ""}})
        logger.info("Updated %s coupling_history documents", result.modified_count)

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info("%s documents: %s", prefix, stats)
    return stats


def migrate_remove_coupling_from_qubit(dry_run: bool = True) -> dict[str, Any]:
    """Remove invalid QubitDocuments created by the seed import bug.

    Due to a bug in SeedImportService, two types of invalid QubitDocuments
    were created:

    1. Coupling-format qids (e.g. "024-Q025", "059-Q062") from coupling
       parameter YAML files were saved as QubitDocument instead of being
       skipped.
    2. Zero-padded duplicate qids (e.g. "000", "001") were created alongside
       the correct non-padded qids (e.g. "0", "1") because the seed import
       normalized "Q000" to "000" which didn't match the existing "0".

    Valid qubit qids are non-padded numeric strings: "0", "1", ..., "143".
    This migration deletes entries matching either invalid pattern.

    Args:
        dry_run: If True, only reports what would be deleted.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.hardware.qubit import QubitDocument

    stats: dict[str, Any] = {
        "total_qubit_documents": 0,
        "coupling_qids": 0,
        "zero_padded_duplicates": 0,
        "total_invalid": 0,
        "deleted": 0,
        "sample_coupling_qids": [],
        "sample_padded_qids": [],
    }

    collection = QubitDocument.get_collection()

    stats["total_qubit_documents"] = collection.count_documents({})

    # 1. Find coupling-format qids (containing "-")
    coupling_filter: dict[str, Any] = {"qid": {"$regex": "-"}}
    stats["coupling_qids"] = collection.count_documents(coupling_filter)

    if stats["coupling_qids"] > 0:
        sample_docs = list(collection.find(coupling_filter, {"qid": 1, "chip_id": 1}).limit(10))
        stats["sample_coupling_qids"] = [
            {"qid": doc["qid"], "chip_id": doc.get("chip_id", "")} for doc in sample_docs
        ]
        logger.info("Coupling qids found: %s", stats["coupling_qids"])
        for item in stats["sample_coupling_qids"]:
            logger.info("  - chip_id=%s, qid=%s", item["chip_id"], item["qid"])

    # 2. Find zero-padded duplicate qids (e.g. "000", "001", "023")
    #    Valid qids are: "0" through "N" (no leading zeros except "0" itself)
    #    Invalid: any pure-numeric qid starting with "0" that has length >= 2
    #    Exclude coupling qids (already counted above)
    padded_filter: dict[str, Any] = {
        "qid": {"$regex": "^0\\d+$"},  # anchored: pure-numeric, no "-"
    }
    stats["zero_padded_duplicates"] = collection.count_documents(padded_filter)

    if stats["zero_padded_duplicates"] > 0:
        sample_docs = list(collection.find(padded_filter, {"qid": 1, "chip_id": 1}).limit(10))
        stats["sample_padded_qids"] = [
            {"qid": doc["qid"], "chip_id": doc.get("chip_id", "")} for doc in sample_docs
        ]
        logger.info("Zero-padded duplicate qids found: %s", stats["zero_padded_duplicates"])
        for item in stats["sample_padded_qids"]:
            logger.info("  - chip_id=%s, qid=%s", item["chip_id"], item["qid"])

    # Use $or for the actual delete, and count the union to get accurate total
    combined_filter: dict[str, Any] = {"$or": [coupling_filter, padded_filter]}
    stats["total_invalid"] = collection.count_documents(combined_filter)

    logger.info(
        "Total QubitDocuments: %s, invalid: %s (coupling=%s, zero-padded=%s), valid after cleanup: %s",
        stats["total_qubit_documents"],
        stats["total_invalid"],
        stats["coupling_qids"],
        stats["zero_padded_duplicates"],
        stats["total_qubit_documents"] - stats["total_invalid"],
    )

    if not dry_run and stats["total_invalid"] > 0:
        result = collection.delete_many(combined_filter)
        stats["deleted"] = result.deleted_count
        logger.info("Deleted %s invalid QubitDocuments", stats["deleted"])

    prefix = "[DRY RUN] Would delete" if dry_run else "Deleted"
    logger.info(
        "%s %s invalid entries from QubitDocument collection", prefix, stats["total_invalid"]
    )

    return stats

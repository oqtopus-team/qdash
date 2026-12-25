"""Import the sources of flows saved as files into their MongoDB flow documents.

Saved flow sources used to live under ``workflow/user_flows/<project>/<name>.py`` on a
filesystem the API and the worker shared, and the ``flows`` document recorded only the
file's path. The source now lives in the document's ``code`` field. This migration reads
each legacy file where it already is and stores its text, so operators move no files.
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pymongo.database import Database

IMPORT_USER_FLOWS_MIGRATION_ID = "import-user-flows-to-mongodb-v1"

LEGACY_USER_FLOWS_DIR_NAME = "user_flows"
# Where the legacy files are, in that order: the API container's mount of the shared
# volume (or of a checkout's ``src/qdash``) in releases that imported from source; the
# read-only ``src/qdash`` mount at /app/source/qdash, which compose.yaml keeps for the Agent now
# that the API image installs qdash as a wheel; and a checkout when the API runs on the host.
LEGACY_USER_FLOW_ROOTS: tuple[Path, ...] = (
    Path("/app/qdash/workflow/user_flows"),
    Path("/app/source/qdash/workflow/user_flows"),
    Path("src/qdash/workflow/user_flows"),
)

logger = logging.getLogger(__name__)


def _legacy_relative_path(file_path: str) -> PurePosixPath | None:
    """The part of a stored flow path below its ``user_flows`` directory."""
    parts = PurePosixPath(file_path.replace("\\", "/")).parts
    if LEGACY_USER_FLOWS_DIR_NAME not in parts:
        return None
    index = len(parts) - 1 - parts[::-1].index(LEGACY_USER_FLOWS_DIR_NAME)
    rest = parts[index + 1 :]
    if not rest or any(part in {"", ".", ".."} for part in rest):
        return None
    return PurePosixPath(*rest)


def _candidate_roots(file_path: str) -> list[Path]:
    """The stored path's own ``user_flows`` directory first, then the known roots."""
    roots: list[Path] = []
    stored = Path(file_path)
    if stored.is_absolute() and LEGACY_USER_FLOWS_DIR_NAME in stored.parts:
        parts = stored.parts
        index = len(parts) - 1 - parts[::-1].index(LEGACY_USER_FLOWS_DIR_NAME)
        roots.append(Path(*parts[: index + 1]))
    roots.extend(root for root in LEGACY_USER_FLOW_ROOTS if root not in roots)
    return roots


def find_legacy_flow_source(file_path: str, roots: list[Path] | None = None) -> Path | None:
    """The legacy source file a stored flow path names, or None when none is readable.

    A candidate counts only when it is a regular file whose resolved location stays inside
    its legacy root, so a symlink that leads out of the flow tree is never read.
    """
    relative = _legacy_relative_path(file_path)
    if relative is None:
        return None
    for root in roots if roots is not None else _candidate_roots(file_path):
        try:
            resolved_root = root.resolve(strict=True)
            candidate = (root / relative).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not candidate.is_relative_to(resolved_root) or not candidate.is_file():
            continue
        return candidate
    return None


def migrate_import_user_flows(
    database: Database[Any],
    dry_run: bool = True,
    *,
    roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Store the source of every flow that still has only a legacy file path.

    A flow whose ``code`` is already set is left alone, so running this again changes
    nothing. A flow whose file is not found keeps its document as it is and is counted in
    ``files_missing``; run ``python -m qdash.dbmodel.migration import-user-flows --execute``
    after making the files readable to import it.

    Args:
        database: The QDash database.
        dry_run: Count what would be imported without writing.
        roots: Legacy ``user_flows`` directories to search instead of the default ones.

    """
    collection = database["flows"]
    stats: dict[str, Any] = {
        "migrated": 0,
        "already_migrated": collection.count_documents({"code": {"$nin": ["", None]}}),
        "files_missing": 0,
        "missing": [],
    }
    pending = collection.find(
        {
            "$or": [{"code": {"$exists": False}}, {"code": {"$in": ["", None]}}],
            "file_path": {"$nin": ["", None]},
        },
        projection={"_id": 1, "project_id": 1, "name": 1, "file_path": 1},
    )
    for document in pending:
        project_id = str(document.get("project_id", ""))
        name = str(document.get("name", ""))
        file_path = str(document["file_path"])
        source = find_legacy_flow_source(file_path, roots)
        code: str | None = None
        if source is not None:
            try:
                code = source.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                logger.warning("Could not read the legacy source of flow '%s' at %s", name, source)
        if code is None or code == "":
            stats["files_missing"] += 1
            stats["missing"].append(f"{project_id}/{name}")
            logger.warning(
                "No legacy source found for flow '%s' of project '%s' (file_path=%s)",
                name,
                project_id,
                file_path,
            )
            continue
        stats["migrated"] += 1
        if dry_run:
            continue
        # Only a document that still has no source is written, so a save that stored one
        # in the meantime wins.
        collection.update_one(
            {
                "_id": document["_id"],
                "$or": [{"code": {"$exists": False}}, {"code": {"$in": ["", None]}}],
            },
            {"$set": {"code": code, "file_path": f"{project_id}/{name}.py"}},
        )
    logger.info(
        "User flow source import%s: migrated=%s already_migrated=%s files_missing=%s",
        " (dry run)" if dry_run else "",
        stats["migrated"],
        stats["already_migrated"],
        stats["files_missing"],
    )
    return stats

"""MongoDB repository for versioned parameter entities."""

import logging
from datetime import datetime
from typing import Any, TypeAlias

from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import ensure_timezone, now
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument

# The stored parameter version (a PROV-DM entity) this repository returns. Services name it
# through this alias so they depend on the repository's contract, not on the persistence model.
ParameterVersionEntity: TypeAlias = ParameterVersionDocument

logger = logging.getLogger(__name__)

# Concurrent writers of one parameter can pick the same next version number; each collision
# is retried with a fresh number, so this bounds a burst of simultaneous writers.
_MAX_VERSION_INSERT_ATTEMPTS = 5


def parameter_version_entity_id(
    *, parameter_name: str, qid: str, execution_id: str, task_id: str
) -> str:
    """The entity ID a parameter version produced by one task result is stored under."""
    return ParameterVersionDocument.generate_entity_id(
        parameter_name=parameter_name,
        qid=qid,
        execution_id=execution_id,
        task_id=task_id,
    )


def _parameter_filter(
    project_id: str,
    parameter_name: str,
    qid: str,
    chip_id: str | None,
) -> dict[str, Any]:
    """The query for one parameter of one qid, scoped to ``chip_id`` unless it is None."""
    query: dict[str, Any] = {
        "project_id": project_id,
        "parameter_name": parameter_name,
        "qid": qid,
    }
    if chip_id is not None:
        query["chip_id"] = chip_id
    return query


def _next_version(
    project_id: str,
    parameter_name: str,
    qid: str,
    chip_id: str | None = None,
) -> int:
    """Get the next version number for a parameter.

    Note: Uses optimistic concurrency - the caller should handle
    DuplicateKeyError by retrying with _next_version() again.
    The unique index on (project_id, chip_id, parameter_name, qid, version)
    ensures no duplicate versions are created.

    Parameters
    ----------
    project_id : str
        Project identifier
    parameter_name : str
        Name of the parameter
    qid : str
        Qubit or coupling identifier
    chip_id : str | None
        Chip identifier; None numbers across every chip

    Returns
    -------
    int
        Next version number (1 if no previous versions exist)

    """
    latest = ParameterVersionDocument.find_one(
        _parameter_filter(project_id, parameter_name, qid, chip_id),
        sort=[("version", DESCENDING)],
    ).run()
    return (latest.version + 1) if latest is not None else 1


def _current_version(
    project_id: str,
    parameter_name: str,
    qid: str,
    chip_id: str | None = None,
) -> ParameterVersionDocument | None:
    """Get the current (latest valid) version of a parameter.

    Parameters
    ----------
    project_id : str
        Project identifier
    parameter_name : str
        Name of the parameter
    qid : str
        Qubit or coupling identifier
    chip_id : str | None
        Chip identifier; None looks across every chip

    Returns
    -------
    ParameterVersionDocument | None
        Current version or None if not found

    """
    query = _parameter_filter(project_id, parameter_name, qid, chip_id)
    query["valid_until"] = None
    result: ParameterVersionDocument | None = ParameterVersionDocument.find_one(
        query, sort=[("version", DESCENDING)]
    ).run()
    return result


def _latest_current_valid_from(
    project_id: str,
    parameter_name: str,
    qid: str,
    chip_id: str | None,
    below_version: int,
) -> datetime | None:
    """The latest ``valid_from`` among current versions numbered below ``below_version``.

    These are the versions a new version numbered ``below_version`` supersedes; its
    ``valid_from`` must not precede theirs, or their validity interval would invert.
    """
    query = _parameter_filter(project_id, parameter_name, qid, chip_id)
    query["valid_until"] = None
    query["version"] = {"$lt": below_version}
    latest: ParameterVersionDocument | None = ParameterVersionDocument.find_one(
        query, sort=[("valid_from", DESCENDING)]
    ).run()
    return ensure_timezone(latest.valid_from) if latest is not None else None


def _invalidate_current(
    project_id: str,
    parameter_name: str,
    qid: str,
    invalidated_at: datetime | None = None,
    chip_id: str | None = None,
    exclude_entity_id: str | None = None,
    below_version: int | None = None,
) -> None:
    """Invalidate every current version of a parameter in one update.

    Parameters
    ----------
    project_id : str
        Project identifier
    parameter_name : str
        Name of the parameter
    qid : str
        Qubit or coupling identifier
    invalidated_at : datetime | None
        Timestamp of invalidation (default: now)
    chip_id : str | None
        Chip identifier; None invalidates on every chip
    exclude_entity_id : str | None
        Entity that stays current, such as the version that supersedes the others
    below_version : int | None
        Only versions numbered lower than this one; a concurrent writer's newer
        version then stays current

    """
    query = _parameter_filter(project_id, parameter_name, qid, chip_id)
    query["valid_until"] = None
    if exclude_entity_id is not None:
        query["entity_id"] = {"$ne": exclude_entity_id}
    if below_version is not None:
        query["version"] = {"$lt": below_version}
    ParameterVersionDocument.find(query).update_many(
        {"$set": {"valid_until": invalidated_at or now()}}
    ).run()


def _supersede_older_versions(
    superseding: ParameterVersionDocument,
    *,
    project_id: str,
    parameter_name: str,
    qid: str,
    chip_id: str,
) -> None:
    """End the validity of the current versions numbered below ``superseding``.

    They end when ``superseding`` starts. Only lower-numbered versions are superseded, so a
    concurrent writer's newer version is never invalidated by this older one.
    """
    _invalidate_current(
        project_id=project_id,
        parameter_name=parameter_name,
        qid=qid,
        invalidated_at=superseding.valid_from,
        chip_id=chip_id,
        exclude_entity_id=superseding.entity_id,
        below_version=superseding.version,
    )


class MongoParameterVersionRepository:
    """MongoDB implementation for parameter version persistence.

    This repository handles versioned parameter storage and retrieval,
    supporting the Entity concept from W3C PROV-DM.

    Example
    -------
        >>> repo = MongoParameterVersionRepository()
        >>> entity = repo.create_version(
        ...     parameter_name="qubit_frequency",
        ...     qid="Q0",
        ...     value=5.123,
        ...     unit="GHz",
        ...     execution_id="20241224-001",
        ...     task_id="task-001",
        ...     project_id="proj-1",
        ... )

    """

    def create_version(
        self,
        *,
        parameter_name: str,
        qid: str,
        value: float | int | str,
        execution_id: str,
        task_id: str,
        project_id: str,
        task_name: str = "",
        chip_id: str = "",
        unit: str = "",
        error: float = 0.0,
        value_type: str = "float",
    ) -> ParameterVersionDocument:
        """Create a new parameter version.

        The new version is inserted first and only then supersedes the older current
        versions of the same parameter on the same chip, so a failed insert never leaves
        the parameter without a current version. A version number taken by a concurrent
        writer is retried with a fresh one. Recording the same task output again (same
        entity ID) returns the stored version unchanged.

        Parameters
        ----------
        parameter_name : str
            Name of the parameter
        qid : str
            Qubit or coupling identifier
        value : float | int | str
            Parameter value
        execution_id : str
            Execution ID
        task_id : str
            Task ID
        project_id : str
            Project identifier
        task_name : str
            Name of the producing task
        chip_id : str
            Chip identifier; versions are numbered and superseded per chip
        unit : str
            Physical unit
        error : float
            Measurement error
        value_type : str
            Type of value

        Returns
        -------
        ParameterVersionDocument
            The created version document, or the stored one for an existing entity ID

        Raises
        ------
        DuplicateKeyError
            When every attempt collides with a concurrent writer's version number

        """
        entity_id = ParameterVersionDocument.generate_entity_id(
            parameter_name=parameter_name,
            qid=qid,
            execution_id=execution_id,
            task_id=task_id,
        )
        attempt = 1
        while True:
            version = _next_version(
                project_id=project_id,
                parameter_name=parameter_name,
                qid=qid,
                chip_id=chip_id,
            )
            # Sampled per attempt and never earlier than a superseded version's start, so a
            # delayed writer or a skewed clock cannot leave valid_until before valid_from.
            current_time = now()
            superseded_from = _latest_current_valid_from(
                project_id=project_id,
                parameter_name=parameter_name,
                qid=qid,
                chip_id=chip_id,
                below_version=version,
            )
            if superseded_from is not None and superseded_from > current_time:
                current_time = superseded_from
            doc = ParameterVersionDocument(
                entity_id=entity_id,
                parameter_name=parameter_name,
                qid=qid,
                value=value,
                value_type=value_type,
                unit=unit,
                error=error,
                version=version,
                valid_from=current_time,
                valid_until=None,
                execution_id=execution_id,
                task_id=task_id,
                task_name=task_name,
                project_id=project_id,
                chip_id=chip_id,
            )
            try:
                doc.insert()
                break
            except DuplicateKeyError:
                existing = self.get_by_entity_id(entity_id)
                if existing is not None:
                    # A previous attempt may have inserted this version and then failed
                    # before superseding the older ones; finish that step idempotently.
                    _supersede_older_versions(
                        existing,
                        project_id=project_id,
                        parameter_name=parameter_name,
                        qid=qid,
                        chip_id=chip_id,
                    )
                    return existing
                if attempt >= _MAX_VERSION_INSERT_ATTEMPTS:
                    raise
                logger.debug(
                    "Version %s of %s on qid=%s chip=%s was taken concurrently; retrying",
                    doc.version,
                    parameter_name,
                    qid,
                    chip_id,
                )
                attempt += 1

        _supersede_older_versions(
            doc,
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            chip_id=chip_id,
        )
        return doc

    def invalidate_current(
        self,
        *,
        project_id: str,
        parameter_name: str,
        qid: str,
        invalidated_at: datetime | None = None,
        chip_id: str | None = None,
    ) -> None:
        """End the validity of the parameter's current version, if it has one.

        ``chip_id`` limits this to one chip; ``None`` ends it on every chip.
        """
        _invalidate_current(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            invalidated_at=invalidated_at,
            chip_id=chip_id,
        )

    def withdraw_version(
        self, *, project_id: str, entity_id: str, restore_previous: bool = True
    ) -> None:
        """Undo a version a writer recorded without the right to, restoring what it superseded.

        While the version is still current, it keeps its place in the history with an empty
        validity (``valid_until`` equal to ``valid_from``), and the newest lower-numbered
        version it superseded becomes current again. Once a later version has superseded it, that later
        version is the current one, so nothing is restored. A writer that learns, after
        recording, that another writer took over the parameter calls this so the other
        writer's version stays the only current one.

        Without ``restore_previous`` the version only ends, and the parameter has no current
        version: what it superseded must not be used again either.
        """
        collection = ParameterVersionDocument.get_collection()
        version = ParameterVersionDocument.find_one(
            {"project_id": project_id, "entity_id": entity_id}
        ).run()
        if version is None:
            return
        withdrawn = collection.update_one(
            {"_id": version.id, "valid_until": None},
            {"$set": {"valid_until": version.valid_from}},
        )
        if not withdrawn.matched_count or not restore_previous:
            return
        # Only the version it directly superseded comes back. Versions recorded within the same
        # millisecond share that end time, and the older of them were already superseded by
        # the newest one, so restoring them too would leave several current versions.
        previous = collection.find_one(
            {
                "project_id": project_id,
                "parameter_name": version.parameter_name,
                "qid": version.qid,
                "chip_id": version.chip_id,
                "version": {"$lt": version.version},
                "valid_until": version.valid_from,
            },
            sort=[("version", DESCENDING)],
        )
        if previous is not None:
            collection.update_one({"_id": previous["_id"]}, {"$set": {"valid_until": None}})

    def restore_current(
        self, *, project_id: str, entity_ids: list[str], invalidated_at: datetime
    ) -> None:
        """Make versions current again that ``invalidate_current`` ended at ``invalidated_at``.

        A parameter that meanwhile gained another current version keeps that one alone.
        """
        if not entity_ids:
            return
        collection = ParameterVersionDocument.get_collection()
        ended = collection.find(
            {
                "project_id": project_id,
                "entity_id": {"$in": entity_ids},
                "valid_until": invalidated_at,
            }
        )
        for row in ended:
            has_current = collection.find_one(
                {
                    "project_id": project_id,
                    "parameter_name": row["parameter_name"],
                    "qid": row["qid"],
                    "chip_id": row.get("chip_id"),
                    "valid_until": None,
                }
            )
            if has_current is None:
                collection.update_one({"_id": row["_id"]}, {"$set": {"valid_until": None}})

    def get_current(
        self,
        project_id: str,
        parameter_name: str,
        qid: str,
        chip_id: str | None = None,
    ) -> ParameterVersionDocument | None:
        """Get the current version of a parameter.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_name : str
            Parameter name
        qid : str
            Qubit or coupling identifier
        chip_id : str | None
            Chip identifier; None looks across every chip

        Returns
        -------
        ParameterVersionDocument | None
            Current version or None

        """
        return _current_version(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            chip_id=chip_id,
        )

    def get_by_entity_id(self, entity_id: str) -> ParameterVersionDocument | None:
        """Get a parameter version by entity ID.

        Parameters
        ----------
        entity_id : str
            Entity identifier

        Returns
        -------
        ParameterVersionDocument | None
            Parameter version or None

        """
        return ParameterVersionDocument.find_one({"entity_id": entity_id}).run()

    def get_version_history(
        self,
        project_id: str,
        parameter_name: str,
        qid: str,
        limit: int = 100,
        chip_id: str | None = None,
    ) -> list[ParameterVersionDocument]:
        """Get version history for a parameter.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_name : str
            Parameter name
        qid : str
            Qubit or coupling identifier
        limit : int
            Maximum number of versions to return
        chip_id : str | None
            When set, only versions recorded on this chip. Qubit ids repeat across
            chips, so an unscoped history mixes values from different devices.

        Returns
        -------
        list[ParameterVersionDocument]
            List of versions, newest first

        """
        query: dict[str, str] = {
            "project_id": project_id,
            "parameter_name": parameter_name,
            "qid": qid,
        }
        if chip_id is not None:
            query["chip_id"] = chip_id
        return list(
            ParameterVersionDocument.find(query)
            .sort([("version", SortDirection.DESCENDING)])
            .limit(limit)
            .run()
        )

    def get_version(
        self,
        project_id: str,
        parameter_name: str,
        qid: str,
        version: int,
    ) -> ParameterVersionDocument | None:
        """Get a specific version of a parameter.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_name : str
            Parameter name
        qid : str
            Qubit or coupling identifier
        version : int
            Version number to retrieve

        Returns
        -------
        ParameterVersionDocument | None
            The specific version, or None if not found

        """
        return ParameterVersionDocument.find_one(
            {
                "project_id": project_id,
                "parameter_name": parameter_name,
                "qid": qid,
                "version": version,
            }
        ).run()

    def get_by_execution(
        self,
        project_id: str,
        execution_id: str,
    ) -> list[ParameterVersionDocument]:
        """Get all parameter versions from an execution.

        Parameters
        ----------
        project_id : str
            Project identifier
        execution_id : str
            Execution ID

        Returns
        -------
        list[ParameterVersionDocument]
            List of parameter versions

        """
        return list(
            ParameterVersionDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                }
            ).run()
        )

    def get_by_task(
        self,
        project_id: str,
        task_id: str,
    ) -> list[ParameterVersionDocument]:
        """Get all parameter versions from a task.

        Parameters
        ----------
        project_id : str
            Project identifier
        task_id : str
            Task ID

        Returns
        -------
        list[ParameterVersionDocument]
            List of parameter versions

        """
        return list(
            ParameterVersionDocument.find(
                {
                    "project_id": project_id,
                    "task_id": task_id,
                }
            ).run()
        )

    def get_recent_by_task_name(
        self,
        *,
        project_id: str,
        qid: str,
        task_name: str,
        limit: int,
        chip_id: str | None = None,
    ) -> list[ParameterVersionDocument]:
        """The newest ``limit`` versions of a qubit or coupling written by ``task_name``.

        ``chip_id`` limits them to one chip; ``None`` keeps every chip.
        """
        query: dict[str, Any] = {"project_id": project_id, "qid": qid, "task_name": task_name}
        if chip_id is not None:
            query["chip_id"] = chip_id
        return list(
            ParameterVersionDocument.find(query)
            .sort([("valid_from", SortDirection.DESCENDING)])
            .limit(limit)
            .run()
        )

    def count(self, project_id: str) -> int:
        """Count parameter versions for a project.

        Parameters
        ----------
        project_id : str
            Project identifier

        Returns
        -------
        int
            Number of parameter versions

        """
        return ParameterVersionDocument.find({"project_id": project_id}).count()

    def get_recent(
        self,
        project_id: str,
        limit: int = 10,
    ) -> list[ParameterVersionDocument]:
        """Get the most recent parameter versions.

        Parameters
        ----------
        project_id : str
            Project identifier
        limit : int
            Maximum number of versions to return

        Returns
        -------
        list[ParameterVersionDocument]
            List of recent parameter versions

        """
        return list(
            ParameterVersionDocument.find({"project_id": project_id})
            .sort([("valid_from", SortDirection.DESCENDING)])
            .limit(limit)
            .run()
        )

    def get_recent_changes(
        self,
        project_id: str,
        *,
        limit: int,
        parameter_names: list[str] | None = None,
        since: datetime | None = None,
    ) -> list[ParameterVersionDocument]:
        """The most recent versions after the first, optionally for some parameters only.

        Parameters
        ----------
        project_id : str
            Project identifier
        limit : int
            Maximum number of versions to return
        parameter_names : list[str] | None
            Parameter names to keep; None or empty keeps every parameter
        since : datetime | None
            Keep only versions that became valid at or after this time

        Returns
        -------
        list[ParameterVersionDocument]
            Versions newer than version 1, most recent first

        """
        query: dict[str, Any] = {"project_id": project_id, "version": {"$gt": 1}}
        if parameter_names is not None and len(parameter_names) > 0:
            query["parameter_name"] = {"$in": parameter_names}
        if since is not None:
            query["valid_from"] = {"$gte": since}
        return list(
            ParameterVersionDocument.find(query)
            .sort([("valid_from", SortDirection.DESCENDING)])
            .limit(limit)
            .run()
        )

    def get_versions_many(
        self,
        project_id: str,
        *,
        keys: list[tuple[str, str, str, int]],
    ) -> list[ParameterVersionDocument]:
        """Specific versions of many parameters in one query.

        Parameters
        ----------
        project_id : str
            Project identifier
        keys : list[tuple[str, str, str, int]]
            ``(chip_id, parameter_name, qid, version)`` keys to fetch. Versions are numbered
            per chip, so a key never matches a version recorded on another chip.

        Returns
        -------
        list[ParameterVersionDocument]
            The stored versions among ``keys``, in no particular order

        """
        if not keys:
            return []
        or_clauses = [
            {"chip_id": chip_id, "parameter_name": name, "qid": qid, "version": version}
            for chip_id, name, qid, version in dict.fromkeys(keys)
        ]
        return list(
            ParameterVersionDocument.find({"project_id": project_id, "$or": or_clauses}).run()
        )

    def get_recent_execution_ids(
        self,
        project_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Get unique execution IDs sorted by most recent.

        Uses MongoDB aggregation to efficiently get distinct execution IDs
        without fetching all parameter versions.

        Parameters
        ----------
        project_id : str
            Project identifier
        limit : int
            Maximum number of execution IDs to return

        Returns
        -------
        list[dict[str, Any]]
            List of dicts with execution_id and latest valid_from

        """
        pipeline = [
            {"$match": {"project_id": project_id}},
            {
                "$group": {
                    "_id": "$execution_id",
                    "latest_valid_from": {"$max": "$valid_from"},
                }
            },
            {"$sort": {"latest_valid_from": -1}},
            {"$limit": limit},
            {
                "$project": {
                    "_id": 0,
                    "execution_id": "$_id",
                    "valid_from": "$latest_valid_from",
                }
            },
        ]
        return list(ParameterVersionDocument.aggregate(pipeline).run())

    def get_all_current(
        self,
        project_id: str,
        *,
        parameter_names: list[str] | None = None,
        limit: int | None = None,
    ) -> list[ParameterVersionDocument]:
        """Get all current (latest valid) parameter versions.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_names : list[str] | None
            Optional filter by parameter name
        limit : int | None
            Optional maximum number of documents to return

        Returns
        -------
        list[ParameterVersionDocument]
            Current versions

        """
        query: dict[str, Any] = {"project_id": project_id, "valid_until": None}
        if parameter_names is not None and len(parameter_names) > 0:
            query["parameter_name"] = {"$in": parameter_names}

        find = ParameterVersionDocument.find(query).sort([("valid_from", SortDirection.DESCENDING)])
        if limit is not None:
            find = find.limit(limit)
        return list(find.run())

    def get_recent_versions_bulk(
        self,
        project_id: str,
        *,
        parameter_names: list[str] | None = None,
        versions_per_param: int = 10,
        chip_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Get recent versions for all (chip_id, parameter_name, qid) keys in one aggregation.

        Qubit ids repeat across chips, so each chip's versions form their own group.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_names : list[str] | None
            Optional filter by parameter names
        versions_per_param : int
            Number of recent versions per (chip_id, parameter_name, qid) key
        chip_id : str | None
            Optional filter by chip

        Returns
        -------
        list[dict[str, Any]]
            List of dicts with chip_id, parameter_name, qid, and versions[]

        """
        match_stage: dict[str, Any] = {"project_id": project_id}
        if parameter_names is not None and len(parameter_names) > 0:
            match_stage["parameter_name"] = {"$in": parameter_names}
        if chip_id is not None:
            match_stage["chip_id"] = chip_id

        # $topN keeps only ``versions_per_param`` rows per group instead of sorting the whole
        # match and pushing every version before slicing (MongoDB 5.2+).
        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {
                "$group": {
                    "_id": {
                        "chip_id": "$chip_id",
                        "parameter_name": "$parameter_name",
                        "qid": "$qid",
                    },
                    "versions": {
                        "$topN": {
                            "n": versions_per_param,
                            "sortBy": {"version": -1},
                            "output": {
                                "version": "$version",
                                "value": "$value",
                                "unit": "$unit",
                                "error": "$error",
                                "entity_id": "$entity_id",
                                "valid_from": "$valid_from",
                                "valid_until": "$valid_until",
                            },
                        }
                    },
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "chip_id": "$_id.chip_id",
                    "parameter_name": "$_id.parameter_name",
                    "qid": "$_id.qid",
                    "versions": 1,
                }
            },
        ]
        return list(ParameterVersionDocument.aggregate(pipeline).run())

    def get_current_many(
        self,
        project_id: str,
        *,
        keys: list[tuple[str, str, str]],
    ) -> list[ParameterVersionDocument]:
        """Get current versions for many ``(chip_id, parameter_name, qid)`` keys."""
        if not keys:
            return []
        or_clauses = [
            {"chip_id": chip_id, "parameter_name": name, "qid": qid}
            for (chip_id, name, qid) in dict.fromkeys(keys)
        ]
        query = {"project_id": project_id, "valid_until": None, "$or": or_clauses}
        return list(ParameterVersionDocument.find(query).run())

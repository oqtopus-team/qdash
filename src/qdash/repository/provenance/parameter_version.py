"""MongoDB repository for versioned parameter entities."""

from typing import Any, TypeAlias

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.provenance import ParameterVersionDocument

# The stored parameter version (a PROV-DM entity) this repository returns. Services name it
# through this alias so they depend on the repository's contract, not on the persistence model.
ParameterVersionEntity: TypeAlias = ParameterVersionDocument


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

        This method:
        1. Invalidates any current version
        2. Gets the next version number
        3. Creates the new version document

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
            Chip identifier
        unit : str
            Physical unit
        error : float
            Measurement error
        value_type : str
            Type of value

        Returns
        -------
        ParameterVersionDocument
            The created version document

        """
        # Invalidate current version
        current_time = now()
        ParameterVersionDocument.invalidate_current(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            invalidated_at=current_time,
        )

        next_version = ParameterVersionDocument.get_next_version(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
        )

        entity_id = ParameterVersionDocument.generate_entity_id(
            parameter_name=parameter_name,
            qid=qid,
            execution_id=execution_id,
            task_id=task_id,
        )

        doc = ParameterVersionDocument(
            entity_id=entity_id,
            parameter_name=parameter_name,
            qid=qid,
            value=value,
            value_type=value_type,
            unit=unit,
            error=error,
            version=next_version,
            valid_from=current_time,
            valid_until=None,
            execution_id=execution_id,
            task_id=task_id,
            task_name=task_name,
            project_id=project_id,
            chip_id=chip_id,
        )
        doc.insert()
        return doc

    def invalidate_current(self, *, project_id: str, parameter_name: str, qid: str) -> None:
        """End the validity of the parameter's current version, if it has one."""
        ParameterVersionDocument.invalidate_current(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
        )

    def get_current(
        self,
        project_id: str,
        parameter_name: str,
        qid: str,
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

        Returns
        -------
        ParameterVersionDocument | None
            Current version or None

        """
        result: ParameterVersionDocument | None = ParameterVersionDocument.get_current_version(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
        )
        return result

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
    ) -> list[ParameterVersionDocument]:
        """The newest ``limit`` versions of a qubit or coupling written by ``task_name``."""
        return list(
            ParameterVersionDocument.find(
                {
                    "project_id": project_id,
                    "qid": qid,
                    "task_name": task_name,
                }
            )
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

        Returns
        -------
        list[ParameterVersionDocument]
            Versions newer than version 1, most recent first

        """
        query: dict[str, Any] = {"project_id": project_id, "version": {"$gt": 1}}
        if parameter_names is not None and len(parameter_names) > 0:
            query["parameter_name"] = {"$in": parameter_names}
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
        keys: list[tuple[str, str, int]],
    ) -> list[ParameterVersionDocument]:
        """Specific versions of many parameters in one query.

        Parameters
        ----------
        project_id : str
            Project identifier
        keys : list[tuple[str, str, int]]
            ``(parameter_name, qid, version)`` triples to fetch

        Returns
        -------
        list[ParameterVersionDocument]
            The stored versions among ``keys``, in no particular order

        """
        if not keys:
            return []
        or_clauses = [
            {"parameter_name": name, "qid": qid, "version": version}
            for name, qid, version in dict.fromkeys(keys)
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
    ) -> list[dict[str, Any]]:
        """Get recent versions for all (parameter_name, qid) pairs in one aggregation.

        Parameters
        ----------
        project_id : str
            Project identifier
        parameter_names : list[str] | None
            Optional filter by parameter names
        versions_per_param : int
            Number of recent versions per (parameter_name, qid) pair

        Returns
        -------
        list[dict[str, Any]]
            List of dicts with parameter_name, qid, and versions[]

        """
        match_stage: dict[str, Any] = {"project_id": project_id}
        if parameter_names is not None and len(parameter_names) > 0:
            match_stage["parameter_name"] = {"$in": parameter_names}

        # $topN keeps only ``versions_per_param`` rows per group instead of sorting the whole
        # match and pushing every version before slicing (MongoDB 5.2+).
        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {
                "$group": {
                    "_id": {"parameter_name": "$parameter_name", "qid": "$qid"},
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
        keys: list[tuple[str, str]],
    ) -> list[ParameterVersionDocument]:
        """Get current versions for many (parameter_name, qid) pairs."""
        if not keys:
            return []
        or_clauses = [{"parameter_name": p, "qid": q} for (p, q) in keys]
        query = {"project_id": project_id, "valid_until": None, "$or": or_clauses}
        return list(ParameterVersionDocument.find(query).run())

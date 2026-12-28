"""MongoDB reads behind the task-result chat context of the Agent.

The Agent builds a chat's context from chips, qubits, couplings, task results, execution
history, calibration notes and parameter versions. These reads look a record up by its
natural keys within one project and return the stored documents. Every read takes the
project ID, so a chip or qubit ID shared by two projects never mixes their records.
"""

from typing import Any, cast

from qdash.dbmodel.execution.calibration_note import CalibrationNoteDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument


class MongoAgentContextRepository:
    """MongoDB implementation of ``AgentContextRepository``.

    ``fallback_query_limit`` caps the task results scanned when the distinct output
    parameter names cannot be read with ``distinct``.
    """

    def __init__(self, fallback_query_limit: int) -> None:
        self._fallback_query_limit = fallback_query_limit

    def load_latest_installed_chip(self, project_id: str) -> ChipDocument | None:
        """The project's most recently installed chip, or None."""
        return ChipDocument.find_one({"project_id": project_id}, sort=[("installed_at", -1)]).run()

    def load_chip(self, project_id: str, chip_id: str) -> ChipDocument | None:
        """The chip with ``chip_id``, or None."""
        return ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()

    def load_qubit(self, project_id: str, chip_id: str, qid: str) -> QubitDocument | None:
        """The qubit ``qid`` of a chip, or None."""
        return QubitDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        ).run()

    def load_coupling(
        self, project_id: str, chip_id: str, coupling_id: str
    ) -> CouplingDocument | None:
        """The coupling ``coupling_id`` of a chip, or None."""
        return CouplingDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": coupling_id}
        ).run()

    def load_task_result(self, project_id: str, task_id: str) -> TaskResultHistoryDocument | None:
        """The task result with ``task_id``, or None."""
        return TaskResultHistoryDocument.find_one(
            {"project_id": project_id, "task_id": task_id}
        ).run()

    def load_completed_task_history(
        self, project_id: str, task_name: str, chip_id: str, qid: str, last_n: int
    ) -> list[TaskResultHistoryDocument]:
        """The latest ``last_n`` completed runs of a task on one qubit, newest first."""
        return (
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "name": task_name,
                    "qid": qid,
                    "status": "completed",
                }
            )
            .sort([("start_at", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_parameter_versions(
        self, project_id: str, parameter_name: str, qid: str, chip_id: str, last_n: int
    ) -> list[ParameterVersionDocument]:
        """The latest ``last_n`` versions of a qubit parameter, newest first."""
        return (
            ParameterVersionDocument.find(
                {
                    "project_id": project_id,
                    "parameter_name": parameter_name,
                    "qid": qid,
                    "chip_id": chip_id,
                }
            )
            .sort([("version", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_parameter_timeseries_docs(
        self, project_id: str, parameter_name: str, chip_id: str, qid: str, last_n: int
    ) -> list[TaskResultHistoryDocument]:
        """The latest ``last_n`` completed results of one qubit that output a parameter."""
        return (
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "qid": qid,
                    "status": "completed",
                    "output_parameter_names": parameter_name,
                }
            )
            .sort([("start_at", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_chip_parameter_timeseries_docs(
        self,
        project_id: str,
        parameter_name: str,
        chip_id: str,
        last_n: int,
        qids: list[str] | None,
    ) -> list[TaskResultHistoryDocument]:
        """Completed results that output a parameter, newest first, for ``qids`` or the chip."""
        query: dict[str, Any] = {
            "project_id": project_id,
            "chip_id": chip_id,
            "status": "completed",
            "output_parameter_names": parameter_name,
        }
        if qids is not None and len(qids) > 0:
            query["qid"] = {"$in": qids}

        return (
            TaskResultHistoryDocument.find(query)
            .sort([("start_at", SortDirection.DESCENDING)])
            .limit(last_n * (len(qids) if qids is not None and len(qids) > 0 else 200))
            .run()
        )

    def load_qubits_for_chip(self, project_id: str, chip_id: str) -> list[QubitDocument]:
        """Every qubit of a chip."""
        return QubitDocument.find({"project_id": project_id, "chip_id": chip_id}).run()

    def load_execution_history_docs(
        self, project_id: str, chip_id: str, status: str | None, tags: list[str] | None, last_n: int
    ) -> list[ExecutionHistoryDocument]:
        """The latest ``last_n`` executions of a chip, filtered by status and tags."""
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}
        if status is not None and status != "":
            query["status"] = status
        if tags is not None and len(tags) > 0:
            query["tags"] = {"$all": tags}

        return (
            ExecutionHistoryDocument.find(query)
            .sort([("start_at", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_task_results(
        self,
        project_id: str,
        chip_id: str,
        task_name: str | None,
        qid: str | None,
        status: str | None,
        execution_id: str | None,
        last_n: int,
    ) -> list[TaskResultHistoryDocument]:
        """The latest ``last_n`` task results of a chip matching the given filters."""
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}
        if task_name is not None and task_name != "":
            query["name"] = task_name
        if qid is not None and qid != "":
            query["qid"] = qid
        if status is not None and status != "":
            query["status"] = status
        if execution_id is not None and execution_id != "":
            query["execution_id"] = execution_id

        return (
            TaskResultHistoryDocument.find(query)
            .sort([("start_at", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_calibration_notes(
        self,
        project_id: str,
        chip_id: str,
        execution_id: str | None,
        task_id: str | None,
        last_n: int,
    ) -> list[CalibrationNoteDocument]:
        """The latest ``last_n`` calibration notes of a chip matching the given filters."""
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}
        if execution_id is not None and execution_id != "":
            query["execution_id"] = execution_id
        if task_id is not None and task_id != "":
            query["task_id"] = task_id

        return (
            CalibrationNoteDocument.find(query)
            .sort([("timestamp", SortDirection.DESCENDING)])
            .limit(last_n)
            .run()
        )

    def load_distinct_output_parameter_names(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[str] | None:
        """The distinct output parameter names of a chip's completed results."""
        query: dict[str, Any] = {
            "project_id": project_id,
            "chip_id": chip_id,
            "status": "completed",
        }
        if qid is not None and qid != "":
            query["qid"] = qid
        collection = TaskResultHistoryDocument.get_collection()
        return cast("list[str] | None", collection.distinct("output_parameter_names", query))

    def load_output_parameter_name_fallback_docs(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[TaskResultHistoryDocument]:
        """Completed results to collect output parameter names from without ``distinct``."""
        query: dict[str, Any] = {
            "project_id": project_id,
            "chip_id": chip_id,
            "status": "completed",
        }
        if qid is not None and qid != "":
            query["qid"] = qid
        return TaskResultHistoryDocument.find(query).limit(self._fallback_query_limit).run()

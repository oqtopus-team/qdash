"""The database reader QDash binds to a backend for its execution's stored calibration."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from qdash.plugin_sdk import TaskResultParameters
from qdash.repository.coupling import MongoCouplingCalibrationRepository
from qdash.repository.qubit import MongoQubitCalibrationRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository


def _parameter_mapping(parameter: Any) -> Any:
    return parameter.model_dump() if isinstance(parameter, BaseModel) else parameter


@dataclass(frozen=True)
class MongoCalibrationDataProvider:
    """Read one project's chip calibration from MongoDB.

    Implements ``qdash.plugin_sdk.CalibrationDataProvider`` and
    ``qdash.plugin_sdk.TaskResultProvider``.
    """

    project_id: str
    chip_id: str
    qubits: MongoQubitCalibrationRepository = field(default_factory=MongoQubitCalibrationRepository)
    couplings: MongoCouplingCalibrationRepository = field(
        default_factory=MongoCouplingCalibrationRepository
    )
    task_results: MongoTaskResultHistoryRepository = field(
        default_factory=MongoTaskResultHistoryRepository
    )

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Stored calibration parameters of qubit ``qid``."""
        return self.qubits.get_calibration_data(
            project_id=self.project_id, chip_id=self.chip_id, qid=qid
        )

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        """Stored calibration parameters of coupling ``qid``."""
        return self.couplings.get_calibration_data(
            project_id=self.project_id, chip_id=self.chip_id, qid=qid
        )

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        """Recorded parameters of the project's task result ``task_id``.

        Task IDs are unique within a project, so the lookup does not filter by chip.
        """
        results = self.task_results.find(
            {"project_id": self.project_id, "task_id": task_id}, limit=1
        )
        if not results:
            return None
        result = results[0]
        return TaskResultParameters(
            input_parameters={
                name: _parameter_mapping(value) for name, value in result.input_parameters.items()
            },
            run_parameters={
                name: _parameter_mapping(value) for name, value in result.run_parameters.items()
            },
        )

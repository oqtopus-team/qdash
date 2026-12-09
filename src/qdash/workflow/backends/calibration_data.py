"""The database reader QDash binds to a backend for its execution's stored calibration."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from qdash.repository.coupling import MongoCouplingCalibrationRepository
from qdash.repository.qubit import MongoQubitCalibrationRepository


@dataclass(frozen=True)
class MongoCalibrationDataProvider:
    """Read one project's chip calibration from MongoDB.

    Implements ``qdash.plugin_sdk.CalibrationDataProvider``.
    """

    project_id: str
    chip_id: str
    qubits: MongoQubitCalibrationRepository = field(default_factory=MongoQubitCalibrationRepository)
    couplings: MongoCouplingCalibrationRepository = field(
        default_factory=MongoCouplingCalibrationRepository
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

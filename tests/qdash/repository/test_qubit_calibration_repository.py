"""Tests for the qubit calibration repository's chip reads."""

from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository.qubit import MongoQubitCalibrationRepository

PROJECT_ID = "proj-1"


def test_get_calibration_data_by_chip_keys_the_chip_qubits_by_qid(init_db: Any) -> None:
    for chip_id, qid, data in (
        ("chip-1", "0", {"t1": {"value": 80}}),
        ("chip-1", "1", {}),
        ("chip-2", "0", {"t1": {"value": 10}}),
    ):
        QubitDocument(
            project_id=PROJECT_ID,
            chip_id=chip_id,
            qid=qid,
            username="alice",
            data=data,
            system_info=SystemInfoModel(),
        ).insert()

    data = MongoQubitCalibrationRepository().get_calibration_data_by_chip(
        project_id=PROJECT_ID, chip_id="chip-1"
    )

    assert data == {"0": {"t1": {"value": 80}}, "1": {}}

"""Tests for the qubit calibration repository's seed-import writes and chip reads."""

from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.qubit import QubitDocument
from qdash.repository.qubit import MongoQubitCalibrationRepository

PROJECT_ID = "proj-1"


def _stored(qid: str) -> QubitDocument:
    doc = QubitDocument.find_one({"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": qid}).run()
    assert doc is not None
    return doc


def test_upsert_parameters_creates_a_missing_qubit(init_db: Any) -> None:
    created = MongoQubitCalibrationRepository().upsert_parameters(
        project_id=PROJECT_ID,
        chip_id="chip-1",
        qid="3",
        user_id="u-1",
        username="alice",
        parameters={"qubit_frequency": {"value": 5.0, "unit": "GHz"}},
    )

    assert created is True
    stored = _stored("3")
    assert (stored.user_id, stored.username, stored.status) == ("u-1", "alice", "active")
    assert stored.data == {"qubit_frequency": {"value": 5.0, "unit": "GHz"}}


def test_upsert_parameters_merges_into_the_project_qubit_of_another_user(init_db: Any) -> None:
    QubitDocument(
        project_id=PROJECT_ID,
        chip_id="chip-1",
        qid="3",
        username="bob",
        data={"qubit_frequency": {"value": 4.9, "unit": "GHz"}, "t1": {"value": 80}},
        system_info=SystemInfoModel(),
    ).insert()

    created = MongoQubitCalibrationRepository().upsert_parameters(
        project_id=PROJECT_ID,
        chip_id="chip-1",
        qid="3",
        user_id="u-1",
        username="alice",
        parameters={"qubit_frequency": {"value": 5.0}},
    )

    assert created is False
    stored = _stored("3")
    assert stored.user_id == "u-1"
    assert stored.username == "bob"
    assert stored.data == {"qubit_frequency": {"value": 5.0, "unit": "GHz"}, "t1": {"value": 80}}
    assert QubitDocument.find_all().count() == 1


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

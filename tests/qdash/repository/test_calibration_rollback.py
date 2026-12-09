"""Tests for calibration writes that restore the previous values when they fail."""

from typing import Any

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.qubit import QubitDocument
from qdash.repository.calibration_rollback import update_calib_data_restoring_on_failure

PROJECT_ID = "proj-1"
QUERY = {"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": "0"}


def _insert_qubit() -> None:
    QubitDocument(
        project_id=PROJECT_ID,
        chip_id="chip-1",
        qid="0",
        username="alice",
        data={"readout_frequency": {"value": 9.0}, "untouched": {"value": 7}},
        system_info=SystemInfoModel(),
    ).insert()


def _data() -> dict[str, Any]:
    row = QubitDocument.get_collection().find_one(QUERY)
    assert row is not None
    return row["data"]


def _apply(parameters: dict[str, Any]) -> None:
    QubitDocument.get_collection().update_one(
        QUERY, {"$set": {f"data.{key}": value for key, value in parameters.items()}}
    )


def _run(write: Any, parameters: dict[str, Any]) -> None:
    update_calib_data_restoring_on_failure(
        is_coupling=False,
        project_id=PROJECT_ID,
        chip_id="chip-1",
        qid="0",
        parameters=parameters,
        write=write,
    )


def test_a_successful_write_keeps_the_new_values(init_db: Any) -> None:
    _insert_qubit()
    parameters = {"readout_frequency": {"value": 10.0}}

    _run(lambda: _apply(parameters), parameters)

    assert _data()["readout_frequency"] == {"value": 10.0}


def test_a_failed_write_restores_the_previous_values(init_db: Any) -> None:
    _insert_qubit()
    parameters = {"readout_frequency": {"value": 10.0}, "added": {"value": 1}}

    def write() -> None:
        _apply(parameters)
        raise RuntimeError("history failed")

    with pytest.raises(RuntimeError, match="history failed"):
        _run(write, parameters)

    assert _data() == {"readout_frequency": {"value": 9.0}, "untouched": {"value": 7}}


def test_a_concurrent_change_is_not_overwritten(init_db: Any) -> None:
    _insert_qubit()
    parameters = {"readout_frequency": {"value": 10.0}}

    def write() -> None:
        _apply({"readout_frequency": {"value": 11.0}})
        raise RuntimeError("history failed")

    with pytest.raises(RuntimeError, match="values changed concurrently"):
        _run(write, parameters)

    assert _data()["readout_frequency"] == {"value": 11.0}


def test_a_missing_target_is_rejected_before_writing(init_db: Any) -> None:
    def write() -> None:
        raise AssertionError("must not write")

    with pytest.raises(ValueError, match="not found"):
        _run(write, {"readout_frequency": {"value": 10.0}})

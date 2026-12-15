from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.repository.coupling import MongoCouplingCalibrationRepository
from qdash.repository.qubit import MongoQubitCalibrationRepository


def _query_result(value: object) -> MagicMock:
    result = MagicMock()
    result.run.return_value = value
    return result


def test_qubit_update_lookup_does_not_fall_back_outside_project() -> None:
    with patch("qdash.repository.qubit.QubitDocument.find_one") as find_one:
        find_one.return_value = _query_result(None)

        data = MongoQubitCalibrationRepository().get_calibration_data_for_update(
            username="alice", project_id="project-1", chip_id="chip-1", qid="1"
        )

    assert data == {}
    find_one.assert_called_once_with(
        {
            "project_id": "project-1",
            "chip_id": "chip-1",
            "qid": "1",
        }
    )


def test_qubit_update_lookup_uses_legacy_scope_without_project() -> None:
    legacy_doc = SimpleNamespace(data={"frequency": {"value": 5.0}})
    with patch("qdash.repository.qubit.QubitDocument.find_one") as find_one:
        find_one.return_value = _query_result(legacy_doc)

        data = MongoQubitCalibrationRepository().get_calibration_data_for_update(
            username="alice", project_id=None, chip_id="chip-1", qid="1"
        )

    assert data == {"frequency": {"value": 5.0}}
    find_one.assert_called_once_with({"username": "alice", "chip_id": "chip-1", "qid": "1"})


def test_coupling_update_lookup_prefers_project_document() -> None:
    project_doc = SimpleNamespace(data={"coupling_strength": {"value": 0.02}})
    with patch("qdash.repository.coupling.CouplingDocument.find_one") as find_one:
        find_one.return_value = _query_result(project_doc)

        data = MongoCouplingCalibrationRepository().get_calibration_data_for_update(
            username="alice", project_id="project-1", chip_id="chip-1", qid="0-1"
        )

    assert data == {"coupling_strength": {"value": 0.02}}
    find_one.assert_called_once_with({"project_id": "project-1", "chip_id": "chip-1", "qid": "0-1"})


@pytest.mark.parametrize(
    ("document", "qid", "label"),
    [
        (QubitDocument, "1", "Qubit"),
        (CouplingDocument, "0-1", "Coupling"),
    ],
)
def test_document_update_does_not_fall_back_outside_project(
    document: type[QubitDocument] | type[CouplingDocument], qid: str, label: str
) -> None:
    with patch.object(document, "find_one") as find_one:
        find_one.return_value = _query_result(None)

        with pytest.raises(ValueError, match=label):
            document.update_calib_data(
                username="alice",
                qid=qid,
                chip_id="chip-1",
                output_parameters={"frequency": {"value": 5.0}},
                project_id="project-1",
            )

    find_one.assert_called_once_with({"project_id": "project-1", "qid": qid, "chip_id": "chip-1"})


@pytest.mark.parametrize(
    ("document", "qid"),
    [(QubitDocument, "1"), (CouplingDocument, "0-1")],
)
def test_document_update_status_stamps_update_time(
    init_db: object, document: type[QubitDocument] | type[CouplingDocument], qid: str
) -> None:
    stale = datetime(2020, 1, 1, tzinfo=UTC)
    document(
        project_id="project-1",
        username="alice",
        qid=qid,
        chip_id="chip-1",
        data={},
        system_info=SystemInfoModel(created_at=stale, updated_at=stale),
    ).save()

    updated = document.update_status(qid=qid, chip_id="chip-1", status="calibrated")

    stored = document.find_one({"qid": qid, "chip_id": "chip-1"}).run()
    assert stored is not None
    assert stored.status == "calibrated"
    assert updated.system_info.updated_at.replace(tzinfo=UTC) > stale
    assert stored.system_info.updated_at.replace(tzinfo=UTC) > stale


@pytest.mark.parametrize(
    ("document", "qid"),
    [(QubitDocument, "1"), (CouplingDocument, "0-1")],
)
def test_document_calib_update_and_delete_record_history(
    init_db: object, document: type[QubitDocument] | type[CouplingDocument], qid: str
) -> None:
    document(
        project_id="project-1",
        username="alice",
        qid=qid,
        chip_id="chip-1",
        data={"frequency": {"value": 5.0, "unit": "GHz"}},
        system_info=SystemInfoModel(),
    ).save()

    updated = document.update_calib_data(
        username="bob",
        qid=qid,
        chip_id="chip-1",
        output_parameters={"frequency": {"value": 5.1}, "t1": {"value": 30.0}},
        project_id="project-1",
    )
    assert updated.username == "bob"
    assert updated.data == {
        "frequency": {"value": 5.1, "unit": "GHz"},
        "t1": {"value": 30.0},
    }

    deleted = document.delete_calib_parameter(
        username="bob", qid=qid, chip_id="chip-1", parameter_name="t1", project_id="project-1"
    )
    assert deleted.data == {"frequency": {"value": 5.1, "unit": "GHz"}}
    with pytest.raises(ValueError, match="Parameter t1 not found"):
        document.delete_calib_parameter(
            username="bob", qid=qid, chip_id="chip-1", parameter_name="t1", project_id="project-1"
        )

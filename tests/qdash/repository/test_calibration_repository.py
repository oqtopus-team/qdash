"""Tests for the field-level non-data writes of qubit and coupling documents."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository.coupling import MongoCouplingCalibrationRepository
from qdash.repository.qubit import MongoQubitCalibrationRepository


def _repository(
    document: type[QubitDocument] | type[CouplingDocument],
) -> MongoQubitCalibrationRepository | MongoCouplingCalibrationRepository:
    if document is QubitDocument:
        return MongoQubitCalibrationRepository()
    return MongoCouplingCalibrationRepository()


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

    updated = _repository(document).update_status(qid=qid, chip_id="chip-1", status="calibrated")

    stored = document.find_one({"qid": qid, "chip_id": "chip-1"}).run()
    assert stored is not None
    assert stored.status == "calibrated"
    assert updated.system_info.updated_at.replace(tzinfo=UTC) > stale
    assert stored.system_info.updated_at.replace(tzinfo=UTC) > stale


@pytest.mark.parametrize(
    ("document", "qid"),
    [(QubitDocument, "1"), (CouplingDocument, "0-1")],
)
def test_a_status_update_from_a_stale_document_keeps_newer_data(
    init_db: object,
    monkeypatch: pytest.MonkeyPatch,
    document: type[QubitDocument] | type[CouplingDocument],
    qid: str,
) -> None:
    document(
        project_id="project-1",
        username="alice",
        qid=qid,
        chip_id="chip-1",
        data={"frequency": {"value": 5.0}},
        system_info=SystemInfoModel(),
    ).insert()
    stale = document.find_one({"qid": qid, "chip_id": "chip-1"}).run()
    assert stale is not None
    document.get_collection().update_one(
        {"qid": qid}, {"$set": {"data.frequency": {"value": 5.1}, "data.t1": {"value": 30.0}}}
    )

    with monkeypatch.context() as patched:
        patched.setattr(document, "find_one", lambda *_args: SimpleNamespace(run=lambda: stale))
        _repository(document).update_status(qid=qid, chip_id="chip-1", status="calibrated")

    stored = document.find_one({"qid": qid, "chip_id": "chip-1"}).run()
    assert stored is not None
    assert stored.status == "calibrated"
    assert stored.data == {"frequency": {"value": 5.1}, "t1": {"value": 30.0}}
